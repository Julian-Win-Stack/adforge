"""What the every-minute check picks up of the work a stopped worker left behind, while another
worker is alive (#2154)."""

import json
import os
import time
from base64 import b64encode
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from billiard.pool import EX_OK, EX_RECYCLE
from celery import Celery, current_app
from celery.signals import worker_process_shutdown
from django.db import connection
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks

from agents import queued_steps, tasks
from agents.models import ToolCall
from chat.models import Session
from jobs import job_locks, product_card, product_look, threads
from jobs.models import Job, PageCustomerPhotoRun, SceneStep
from jobs.threads import BackgroundPool

pytestmark = pytest.mark.django_db


@contextmanager
def _held_by_another_worker(lock: int, key: str) -> Iterator[None]:
    """A keyed lock held on a connection of its own, as by a worker's thread."""
    other = connection.copy()
    try:
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", [lock, key])
        yield
    finally:
        other.close()


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Which background reads the check starts."""
    reads: list[str] = []

    def pool(name: str) -> SimpleNamespace:
        return SimpleNamespace(submit=lambda *_: reads.append(name))

    monkeypatch.setattr(product_card, "_reading", pool("card"))
    monkeypatch.setattr(product_look, "_writing", pool("size"))
    return reads


@pytest.fixture
def job() -> Job:
    return Job.start(Session.objects.create())


def _save(job: Job, **fields: str) -> None:
    type(job.product).objects.filter(pk=job.product_id).update(page_html_key="page", **fields)


def test_a_pending_card_is_started_again_only_when_no_worker_reads_it(
    job: Job, started: list[str]
) -> None:
    _save(job, product_card_status=product_card.PENDING)

    with _held_by_another_worker(job_locks.PRODUCT_CARD_LOCK, str(job.product_id)):
        tasks.fail_dead_steps()
    assert started == []

    tasks.fail_dead_steps()
    assert started == ["card"]


@pytest.mark.parametrize("lock", [job_locks.PRODUCT_LOOK_LOCK, job_locks.PRODUCT_SIZE_LOCK])
def test_a_pending_size_is_started_again_only_when_no_worker_reads_it(
    job: Job, started: list[str], lock: int
) -> None:
    _save(job, product_look_status="ready", longest_side_status=product_look.SIZE_PENDING)

    with _held_by_another_worker(lock, str(job.product_id)):
        tasks.fail_dead_steps()
    assert started == []

    tasks.fail_dead_steps()
    assert started == ["size"]


def test_a_size_that_waits_for_customer_photos_is_left_to_them(
    job: Job, started: list[str], settings: Any
) -> None:
    settings.CUSTOMER_PHOTOS = True
    _save(job, product_look_status="ready", longest_side_status=product_look.SIZE_PENDING)
    PageCustomerPhotoRun.objects.create(product=job.product, job=job, page_key="page")

    tasks.fail_dead_steps()

    assert started == []


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The scene steps the check sends to the workers."""
    steps: list[int] = []
    monkeypatch.setattr(tasks.run_scene_step, "delay", steps.append)
    return steps


type MakeStep = Callable[..., SceneStep]


@pytest.fixture
def step(job: Job) -> MakeStep:
    """Makes a running scene step that was sent `minutes` ago."""

    def make(minutes: float, **fields: Any) -> SceneStep:
        assert job.session is not None
        call = ToolCall.objects.create(
            session=job.session, job=job, agent="producer", tool="film", call_id="1", arguments={}
        )
        return job.scenes.create(number=1, line="See our mug.").steps.create(
            tool_call=call,
            kind=SceneStep.Kind.FILM_SCENE,
            seen_at=timezone.now() - timedelta(minutes=minutes),
            **fields,
        )

    return make


def _check(capture: DjangoCaptureOnCommitCallbacks) -> None:
    with capture(execute=True):
        tasks.fail_dead_steps()


def test_a_step_nobody_took_is_sent_again_once(
    step: MakeStep,
    sent: list[int],
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    monkeypatch.setattr(queued_steps, "waiting", set)
    lost = step(minutes=3)

    _check(django_capture_on_commit_callbacks)
    _check(django_capture_on_commit_callbacks)

    assert sent == [lost.pk]


def test_a_step_still_in_the_queue_is_never_sent_again(
    step: MakeStep,
    sent: list[int],
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    waits = step(minutes=60)
    monkeypatch.setattr(queued_steps, "waiting", lambda: {waits.pk})

    _check(django_capture_on_commit_callbacks)

    assert sent == []


def test_a_fresh_step_and_one_a_worker_took_are_left_alone(
    step: MakeStep,
    sent: list[int],
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    fresh = step(minutes=1)
    _check(django_capture_on_commit_callbacks)
    # Three minutes without its heartbeat: fail_dead_steps ends it after five.
    SceneStep.objects.filter(pk=fresh.pk).update(
        taken_at=timezone.now(), seen_at=timezone.now() - timedelta(minutes=3)
    )
    _check(django_capture_on_commit_callbacks)

    assert sent == []


def test_the_queue_says_which_step_a_message_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    # Celery takes this over the broker given below, and the messages would go to a real queue.
    monkeypatch.delenv("CELERY_BROKER_URL", raising=False)
    # Not the current app, or every later test in this process would send its tasks to it.
    app = Celery(broker="memory://", set_as_current=False)

    def message(name: str, *args: object, **kwargs: object) -> bytes:
        app.send_task(name, args=args, kwargs=kwargs)
        with app.connection_for_read() as queue:
            channel: Any = queue.default_channel
            # Redis keeps this same message as JSON.
            return json.dumps(channel._get("celery")).encode()

    assert queued_steps._step_in(message(tasks.run_scene_step.name, 7548)) == 7548
    assert queued_steps._step_in(message(tasks.run_scene_step.name, 9, resume_from="now")) == 9
    assert queued_steps._step_in(message(tasks.fail_dead_steps.name)) is None
    assert queued_steps._step_in(message(tasks.run_producer.name, "a-session")) is None


def test_the_waiting_steps_are_read_from_the_workers_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b64encode(b"[[7548], {}, {}]").decode()
    message = json.dumps({"headers": {"task": tasks.run_scene_step.name}, "body": body}).encode()
    held = {"celery": [message]}
    client = SimpleNamespace(lrange=lambda name, *_: held.get(name, []))
    queue = SimpleNamespace(default_channel=SimpleNamespace(client=client))
    app = SimpleNamespace(connection_for_read=lambda: nullcontext(queue), conf=current_app.conf)
    monkeypatch.setattr(queued_steps, "current_app", app)

    assert queued_steps.waiting() == {7548}


@pytest.mark.parametrize(
    ("exitcode", "resumable", "finishes"),
    [(EX_OK, True, True), (EX_RECYCLE, False, True), (EX_RECYCLE, True, False)],
    ids=["told to stop", "recycled, can't resume", "recycled, can resume"],
)
def test_a_worker_process_that_ends_finishes_its_background_work(
    monkeypatch: pytest.MonkeyPatch, exitcode: int, resumable: bool, finishes: bool
) -> None:
    """A recycled one may hold a new task already, which waits as long as it does."""
    monkeypatch.setattr(threads, "_background_pools", [])
    pool = BackgroundPool(max_workers=1, name="test", resumable=resumable)
    # A pool used before the fork, as by a worker that started alone.
    pool.submit(int).result(5)
    reads, writes = os.pipe()

    def read_slowly() -> None:
        time.sleep(0.3)
        os.write(writes, b"finished")

    child = os.fork()
    if child == 0:
        # Ends as Celery's processes do: the signal, then an exit that waits for no thread.
        try:
            pool.submit(read_slowly)
            worker_process_shutdown.send(sender=None, pid=os.getpid(), exitcode=exitcode)
        finally:
            os._exit(0)
    os.waitpid(child, 0)
    os.close(writes)
    with os.fdopen(reads, "rb") as said:
        assert said.read() == (b"finished" if finishes else b"")
