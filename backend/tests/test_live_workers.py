"""What a worker does as it starts, by whether another worker is still alive (spec #2062)."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from celery import Celery, Task
from celery.signals import worker_ready
from celery.worker.control import Panel
from django.apps import apps
from django.conf import settings
from django.db import connection
from django.utils import timezone
from pytest_django import DjangoCaptureOnCommitCallbacks

from adforge.celery import take_tasks_again
from agents import live_workers, tasks
from agents.models import ToolCall
from chat.models import PictureProgress, Session, StepLine
from jobs import step_lines
from jobs.models import Job, PageCustomerPhotoRun, PageVideoWatch, SceneStep

# A worker's main process: it says it is alive, and a stop signal only makes it finish up. It
# ends when its input closes, so a test run that is killed leaves none behind. The signal can
# land at any moment, so its handler avoids `print` and nothing here blocks for good.
_WORKER = """
import os
import select
import signal
import sys
from agents import live_workers

signal.signal(signal.SIGTERM, lambda *_: os.write(1, b"finishing its tasks\\n"))
assert live_workers.say_this_worker_is_alive()
print("alive beside another" if live_workers.another_is_alive() else "alive alone", flush=True)
while not select.select([sys.stdin], [], [], 0.1)[0]:
    pass
"""

type StartWorker = Callable[[], subprocess.Popen[str]]


@pytest.fixture
def start_worker(db: None) -> Iterator[StartWorker]:
    """Starts another worker, a process of its own on this test's database. It is the only one
    there, so it must count itself as alone."""
    at = connection.settings_dict
    started: list[subprocess.Popen[str]] = []

    def start() -> subprocess.Popen[str]:
        worker = subprocess.Popen(
            [sys.executable, "-c", _WORKER],
            cwd=settings.BASE_DIR,
            env={
                **os.environ,
                "DJANGO_SETTINGS_MODULE": "adforge.settings",
                "DATABASE_URL": f"postgres://{at['USER']}:{at['PASSWORD']}"
                f"@{at['HOST']}:{at['PORT'] or 5432}/{at['NAME']}",
            },
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        started.append(worker)
        assert _says(worker) == "alive alone"
        return worker

    yield start
    for worker in started:
        worker.kill()
        worker.communicate()
    assert _gone_within(seconds=5)


def _says(worker: subprocess.Popen[str]) -> str:
    assert worker.stdout is not None
    return str(worker.stdout.readline().strip())


def _holders() -> list[int]:
    """The Postgres process behind each worker's lock on this test's database."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pid FROM pg_locks JOIN pg_database ON pg_database.oid = database WHERE"
            " datname = current_database() AND locktype = 'advisory' AND classid = %s::oid",
            [live_workers.ALIVE_LOCK],
        )
        return [pid for (pid,) in cursor.fetchall()]


def _gone_within(seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while live_workers.another_is_alive():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


@pytest.fixture
def everything_running(db: None, settings: Any) -> Session:
    """A chat with one of each thing a worker that starts alone deals with."""
    settings.CUSTOMER_PHOTOS = True
    now = timezone.now()
    session = Session.objects.create(
        producer_running=True, producer_seen_at=now, producer_copy=uuid4()
    )
    job = Job.start(session)
    type(job.product).objects.filter(pk=job.product_id).update(
        page_html_key="page", product_card_status="pending", longest_side_status="pending"
    )
    PageVideoWatch.objects.create(
        product=job.product, job=job, page_key="page", status=PageVideoWatch.Status.RUNNING
    )
    PageCustomerPhotoRun.objects.create(
        product=job.product, job=job, page_key="page", status=PageCustomerPhotoRun.Status.RUNNING
    )
    StepLine.objects.create(session=session, action=step_lines.WATCHING_PAGE_VIDEOS)
    scene = job.scenes.create(number=1, line="See our mug.")
    for kind in (SceneStep.Kind.FILM_SCENE, SceneStep.Kind.CLIP):
        call = ToolCall.objects.create(
            session=session, job=job, agent="producer", tool="film", call_id=kind, arguments={}
        )
        scene.steps.create(tool_call=call, kind=kind, taken_at=now, seen_at=now)
    PictureProgress.objects.create(tool_call=call, width=1, height=1, usual_seconds=30)
    return session


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The name of each task sent out."""
    sent: list[str] = []
    monkeypatch.setattr(Task, "apply_async", lambda task, *_, **__: sent.append(task.name))
    return sent


def _every_row() -> dict[str, list[dict[str, Any]]]:
    return {
        model._meta.label: list(model._base_manager.order_by("pk").values())
        for app in ("agents", "chat", "jobs", "gateway")
        for model in apps.get_app_config(app).get_models()
    }


def test_a_worker_that_starts_beside_a_live_one_leaves_everything_alone(
    everything_running: Session,
    queued: list[str],
    start_worker: StartWorker,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    before = _every_row()
    start_worker()

    with django_capture_on_commit_callbacks(execute=True) as after_commit:
        tasks.carry_on_after_the_worker_starts()

    assert _every_row() == before
    assert (queued, after_commit) == ([], [])


def test_a_worker_counts_as_alive_while_it_finishes_its_tasks_and_not_after(
    start_worker: StartWorker,
) -> None:
    worker = start_worker()
    worker.send_signal(signal.SIGTERM)
    assert _says(worker) == "finishing its tasks"

    assert live_workers.another_is_alive()

    worker.kill()
    worker.wait()
    assert _gone_within(seconds=5)


def test_a_live_worker_whose_connection_drops_counts_again_before_a_starting_one_asks(
    start_worker: StartWorker,
) -> None:
    start_worker()
    (dropped,) = _holders()
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [dropped])
        assert cursor.fetchone() == (True,)

    deadline = time.monotonic() + live_workers.TAKE_BACK_SECONDS
    while _holders() in ([], [dropped]):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert live_workers.another_is_alive()


@pytest.mark.parametrize("said", [True, False])
def test_a_starting_worker_says_it_is_alive_and_waits_before_it_carries_on(
    monkeypatch: pytest.MonkeyPatch, said: bool
) -> None:
    done: list[object] = []

    def say() -> bool:
        done.append("says it is alive")
        return said

    monkeypatch.setattr(live_workers, "say_this_worker_is_alive", say)
    monkeypatch.setattr(time, "sleep", done.append)
    monkeypatch.setattr(
        tasks, "carry_on_after_the_worker_starts", lambda: done.append("carries on")
    )

    worker_ready.send(sender=None)

    carried_on = [live_workers.TAKE_BACK_SECONDS, "carries on"]
    assert done == ["says it is alive", *(carried_on if said else [])]


def test_the_same_container_starting_again_counts_as_alone(
    everything_running: Session,
    queued: list[str],
    start_worker: StartWorker,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    crashed = start_worker()
    crashed.kill()
    crashed.wait()
    assert _gone_within(seconds=5)

    with django_capture_on_commit_callbacks(execute=True):
        tasks.carry_on_after_the_worker_starts()

    statuses = dict(SceneStep.objects.values_list("kind", "status"))
    assert statuses[SceneStep.Kind.CLIP] == SceneStep.Status.FAILED
    assert tasks.run_scene_step.name in queued
    assert tasks.run_producer.name in queued


def test_a_worker_told_to_take_tasks_again_still_does_after_it_reconnects() -> None:
    """A deploy that fails undoes its pause. The queues a worker reads after its connection to
    Redis drops are `consume_from`, which Celery's own pause empties."""
    # Not the current app, or every later test in this process would send its tasks to it.
    app = Celery(broker="memory://", set_as_current=False)
    reads: list[str] = []
    consumer = SimpleNamespace(app=app, add_task_queue=reads.append, call_soon=lambda do: do())
    app.amqp.queues.deselect(["celery"])
    assert not app.amqp.queues.consume_from

    take_tasks_again(SimpleNamespace(consumer=consumer))

    assert reads == ["celery"]
    # By this name deploy/deploy.sh reaches it in a running worker.
    assert "take_tasks_again" in Panel.data
    assert list(app.amqp.queues.consume_from) == ["celery"]


# A real worker on a queue in memory, in a process of its own: Celery makes a test's worker the
# current app. It prints which tasks ran before and after it was told to take them. Without
# Django, which takes seconds to load and has no part in this.
_WAITING_WORKER = """
import os
import sys
import time
from pathlib import Path
from celery import Celery
from celery.contrib.testing.worker import start_worker
from django.conf import settings
import adforge.celery

adforge.celery.TAKE_NO_TASKS_YET = Path(sys.argv[1])
del os.environ["DJANGO_SETTINGS_MODULE"]
settings.configure()
app = Celery(broker="memory://")
app.conf.broker_transport_options = {"polling_interval": 0.01}
done = []

@app.task(ignore_result=True)
def note():
    done.append(1)

def wait(seconds):
    until = time.monotonic() + seconds
    while not done and time.monotonic() < until:
        time.sleep(0.02)
    return "took it" if done else "left it"

with start_worker(app, perform_ping_check=False):
    note.delay()
    print(wait(0.5))
    app.control.broadcast("take_tasks_again")
    print(wait(10), flush=True)
    os._exit(0)
"""


def test_a_worker_takes_no_task_until_told_only_at_the_one_start_a_deploy_makes(
    tmp_path: Path,
) -> None:
    mark = tmp_path / "mark"

    def start() -> list[str]:
        ran = subprocess.run(
            [sys.executable, "-c", _WAITING_WORKER, str(mark)],
            cwd=settings.BASE_DIR,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert ran.returncode == 0, ran.stderr
        return ran.stdout.splitlines()

    mark.write_text(Path("/proc/sys/kernel/random/boot_id").read_text())
    assert start() == ["left it", "took it"]
    # The same container started again, by a crash say.
    assert start() == ["took it", "took it"]
    # The machine rebooted before the worker had read its mark.
    mark.write_text("another-boot\n")
    assert start() == ["took it", "took it"]
