"""The watcher: every page video with a file is watched by the video model after the page's
text and photos are kept. It writes the video's moments (one action each, at most the video API's
longest piece), a look frame per product state, and the product's colour. The transcriber
writes what is said before the watch. The moments are kept on the video, the look frames
are pulled with ffmpeg into the library, and
the planner keeps getting the transcript and the video pictures as before. Driven through the
chat from the shop owner's link, with the picker's picked players set by the test and the
watcher faked at the gateway; ffmpeg real on tiny files."""

import io
import re
import subprocess
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import PIL.Image
import pytest
from django.conf import settings
from django.db.models.signals import post_save
from django.utils import timezone
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents import page_video_watch, tasks
from agents.models import SystemNote
from chat.models import Session, StepLine
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ModelRequest, Turn
from jobs import library_items, product_look, product_videos, step_lines, watcher, work
from jobs.library import LookFrame, PagePhoto, library_of, watch_of
from jobs.models import Job, PageVideoWatch, Product, ProductVideo
from jobs.notices import FRAME_WORDS, NO_PRODUCT_PHOTO, warnings_for_ad
from jobs.threads import closing_its_connection

from .conftest import (
    MUG_FRONT,
    SHAMPOO_PHOTO_PATH,
    FakeFirecrawl,
    a_video,
    chat,
    given_to_the_producer,
    paid_for,
    producer_turns,
    recorded,
    results_of,
)
from .test_producer_page import notices
from .test_producer_restarts import (
    WorkerStopped,
    the_producer_died,
    the_worker_stops,
    times_paid_for,
)
from .test_producer_sees_the_page import given_tool
from .test_product_videos import picks_videos, player, read, tiny_mp4  # noqa: F401
from .test_scene_step_lines import _line, _step
from .test_write_plan import MIXED_SCENES, free_plan_from, free_scene_from, plan, with_plan_detail


def video_warnings(api: APIClient, session_id: str) -> list[tuple[str, str]]:
    """What is recorded about the page's videos, as (level, text): it is the developer's to
    know, so none of it is in the shop owner's chat (spec #272)."""
    counts = set(recorded(api, session_id, kind=FRAME_WORDS.name))
    told = [
        warning
        for warning in recorded(api, session_id)
        if "video" in warning[1] and warning not in counts
    ]
    assert not [notice for notice in notices(api, session_id) if notice in told]
    return told


def watch_news() -> str:
    """The background watch outcome in the Producer's latest conversation."""
    return "\n".join(
        item["text"]
        for item in given_to_the_producer(producer_turns())
        if item.get("kind") == "step_finished"
    )


pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def made_video(
    tmp_path_factory: pytest.TempPathFactory, name: str, source: str, *more: str
) -> bytes:
    made = tmp_path_factory.mktemp("video") / name
    subprocess.run(
        [settings.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", source, *more, str(made)],
        check=True,
    )
    return made.read_bytes()


@pytest.fixture(scope="module")
def tiny_webm(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """A real three-second WebM, 96 by 64 px, of a moving pattern unlike tiny_mp4's."""
    return made_video(
        tmp_path_factory, "tiny.webm", "mandelbrot=size=96x64:rate=10", "-t", "3", "-c:v", "libvpx"
    )


@pytest.fixture(scope="module")
def long_mp4(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """A real 24-second video, 32 by 32 px, long enough for an action over 15 s."""
    return made_video(
        tmp_path_factory, "long.mp4", "testsrc=size=32x32:rate=2", "-t", "24", "-pix_fmt", "yuv420p"
    )


def look_frame(second: float, label: str, **fields: str) -> dict[str, Any]:
    return {
        "second": second,
        "kind": "state",
        "side": "front",
        "alone": "yes",
        "colour": "black",
        "target": "",
        "label": label,
        **fields,
    }


def moment(start: float, end: float, happens: str) -> dict[str, Any]:
    return {"start": start, "end": end, "happens": happens, "on_screen": f"Hands. {happens}"}


def watched(**fields: Any) -> dict[str, Any]:
    return {
        "shows_this_product": True,
        "moments": [],
        "look_frames": [],
        "colour": "black",
        **fields,
    }


# The 2 s MP4: two moments, written out of time order, one look frame, words said.
DEMO = watched(
    moments=[moment(1.0, 2.0, "The lid is put back on."), moment(0.0, 1.0, "The lid comes off.")],
    look_frames=[look_frame(0.5, "The bottle, lid off, pump showing.")],
)
# The 3 s WebM: one moment, one look frame of it in use, nothing said.
HOW_TO = watched(
    moments=[moment(0.0, 3.0, "Two pumps are worked into wet hair.")],
    look_frames=[
        look_frame(2.0, "The shampoo lathered in wet hair.", kind="in-use", side="none", alone="no")
    ],
    colour="green",
)


def serve(httpserver: HTTPServer, path: str, data: bytes, content_type: str) -> None:
    httpserver.expect_request(path).respond_with_data(data, content_type=content_type)


def picture_of(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as shown:
        shown.load()
        return shown


@pytest.mark.parametrize("page_photo", [True, False], ids=["with-photo", "video-only"])
def test_the_owner_gets_the_first_reply_while_the_page_video_is_still_watching(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    page_photo: bool,
) -> None:
    if not page_photo:
        _pick_only_videos(monkeypatch)
    serve(httpserver, "/cdn/videos/demo.mp4", a_video(64, 96, sound=True, seconds=2), "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    watching = threading.Event()
    release = threading.Event()

    def watch() -> dict[str, Any]:
        watching.set()
        assert release.wait(60)
        return DEMO

    fake_model.respond("watch_video", watch)
    fake_model.respond("transcribe_product_video", {"text": "Twist the lid."})
    with ThreadPoolExecutor() as pool:

        def run_in_background(watch_id: int) -> None:
            pool.submit(
                copy_context().run, closing_its_connection, tasks.run_page_video_watch, watch_id
            )

        monkeypatch.setattr(tasks.run_page_video_watch, "delay", run_in_background)
        first = pool.submit(
            copy_context().run, closing_its_connection, read, fake_model, say, shampoo_page_url
        )
        try:
            assert watching.wait(60)
            first.result(timeout=30)
            assert ("agent", "Done.") in chat(api, session_id)
            assert page_video_watch.WATCHING in given_tool("read_page")[0]["result"]
            assert "ask the shop owner to attach" not in given_tool("read_page")[0]["result"]
            assert not ModelCall.objects.filter(purpose=product_look.PURPOSE).exists()
            assert not recorded(api, session_id, kind=NO_PRODUCT_PHOTO.name)
            before = chat(api, session_id)
            turns = producer_turns()
            assert _line(api, session_id) == _step(step_lines.WATCHING_PAGE_VIDEOS)
            session = Session.objects.get(pk=session_id)
            assert not session.producer_running
            first_ad = session.jobs.get()
            second_ad = Job.start(session)
            shared_watch = PageVideoWatch.objects.get(product=second_ad.product)
            assert shared_watch.job_id == first_ad.pk
            line = StepLine.objects.get(page_video_watch=shared_watch)
            assert line.session_id == session.pk and line.job_id is None
            assert _line(api, session_id) == _step(step_lines.WATCHING_PAGE_VIDEOS)
            assert page_video_watch.in_progress(second_ad)
            page_video_watch.resume(second_ad)
            tasks.run_page_video_watch(shared_watch.pk)
            assert PageVideoWatch.objects.count() == 1
            other = api.post("/api/sessions/", {}, format="json").json()["id"]
            assert (
                api.post(
                    f"/api/sessions/{other}/messages/", {"text": "Hi"}, format="json"
                ).status_code
                == 409
            )
        finally:
            release.set()

    assert chat(api, session_id) == before
    assert producer_turns() == turns
    assert _line(api, session_id) is None
    assert not StepLine.objects.filter(page_video_watch=shared_watch).exists()
    shared = page_video_watch.wait_for_watch(second_ad)
    assert shared is not None and shared.pk == shared_watch.pk and shared.evidence_id is not None
    assert second_ad.product.videos.count() == 1
    assert times_paid_for("watch_video") == 1
    [written] = ModelCall.objects.filter(purpose=product_look.PURPOSE)
    pictures = library_of(second_ad)
    assert [item["key"] for item in written.images[:-1]] == [item.file for item in pictures]
    assert isinstance(pictures[-1].source, LookFrame)
    the_producer_died(session_id)
    tasks.restart_dead_producers()
    assert chat(api, session_id) == before
    assert producer_turns() == turns
    saved_note = SystemNote.objects.get(kind=SystemNote.Kind.PAGE_VIDEOS)
    assert saved_note.session_id == session.pk and saved_note.ad is None
    assert saved_note.read_at is None and "$" not in saved_note.text
    fake_model.respond("produce", turn(says="The video shows how to open the bottle."))
    say("What was in the video?")
    note = _assert_video_evidence(given_to_the_producer(producer_turns()))
    assert "Twist the lid." in note["text"]
    assert {(picture["label"], picture["key"]) for picture in note["pictures"]} <= {
        (image.label, image.key) for image in fake_model.turns_taken[-1].images
    }
    saved_note.refresh_from_db()
    assert saved_note.read_at is not None


def _pick_only_videos(monkeypatch: pytest.MonkeyPatch) -> None:
    pick = work.pick_photos

    def picked(job: Job, read: work.PageRead) -> work.Picked:
        return replace(pick(job, read), urls=[])

    monkeypatch.setattr(work, "pick_photos", picked)


def _assert_video_evidence(given: list[dict[str, Any]]) -> dict[str, Any]:
    [note] = [
        part
        for part in given
        if part.get("kind") == "step_finished" and "Finished watching" in part["text"]
    ]
    assert "The lid comes off." in note["text"]
    assert "The bottle, lid off, pump showing." in note["text"]
    assert note["pictures"]
    assert all(file_store.exists(picture["key"]) for picture in note["pictures"])
    return note


def test_an_owner_photo_can_be_kept_while_a_video_frames_face_is_noted(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    noting_video_frame = threading.Event()
    release = threading.Event()

    def note(request: ModelRequest[Any]) -> dict[str, Any]:
        if " at " in request.handoff.model_dump()["photo"]:
            noting_video_frame.set()
            assert release.wait(60)
        return {"has_face": False}

    fake_model.answer_unscripted("note_face", note)
    fake_model.respond("watch_video", DEMO)
    with ThreadPoolExecutor() as pool:
        monkeypatch.setattr(
            tasks.run_page_video_watch,
            "delay",
            lambda watch_id: pool.submit(
                copy_context().run, closing_its_connection, tasks.run_page_video_watch, watch_id
            ),
        )
        read(fake_model, say, shampoo_page_url)
        try:
            assert noting_video_frame.wait(60)
            fake_model.respond(
                "produce",
                turn(calls=[("use_photos", {"photos": [{"photo": 1, "shows": "the product"}]})]),
                turn(says="I kept your photo."),
            )
            upload = pool.submit(
                copy_context().run,
                closing_its_connection,
                say,
                "Use this product photo.",
                ("photo.png", MUG_FRONT),
            )
            upload.result(timeout=30)
            assert "Added 1" in results_of("use_photos")[-1]
        finally:
            release.set()

    photos = Job.objects.get().product.photos.all()
    assert list(photos.filter(from_video=None).values_list("position", flat=True)) == [1, 2]
    video_positions = list(photos.exclude(from_video=None).values_list("position", flat=True))
    assert video_positions
    assert video_positions == list(range(3, 3 + len(video_positions)))


def test_a_queued_page_watch_waits_for_pause_and_the_one_ad_limit(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    queued: list[int] = []
    monkeypatch.setattr(tasks.run_page_video_watch, "delay", queued.append)
    read(fake_model, say, shampoo_page_url)
    (watch_id,) = queued
    fake_model.respond("produce", turn(says="Paused."))
    pressed = api.post(f"/api/sessions/{session_id}/pause/", {}, format="json")
    assert pressed.json()["paused"]
    tasks.run_page_video_watch(watch_id)
    page_video_watch.recover(worker_started=True)
    assert queued == [watch_id]
    assert times_paid_for("watch_video") == 0

    fake_model.respond("produce", turn(says="Continuing."))
    say("Go on.")
    assert queued == [watch_id, watch_id]
    other = api.post("/api/sessions/", {}, format="json").json()["id"]
    Session.objects.filter(pk=other).update(producer_running=True)
    tasks.run_page_video_watch(watch_id)
    assert PageVideoWatch.objects.get().status == PageVideoWatch.Status.QUEUED
    assert times_paid_for("watch_video") == 0

    Session.objects.filter(pk=other).update(producer_running=False)
    page_video_watch.recover(worker_started=True)
    assert queued == [watch_id, watch_id, watch_id]
    fake_model.respond("watch_video", DEMO)
    tasks.run_page_video_watch(queued[-1])
    assert PageVideoWatch.objects.get().status == PageVideoWatch.Status.FINISHED
    assert times_paid_for("watch_video") == 1


def test_a_same_link_reread_retires_the_old_watch_and_notes_together(
    fake_model: FakeModel,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    httpserver.expect_request(SHAMPOO_PHOTO_PATH).respond_with_data(
        "<html>Gone</html>", content_type="text/html"
    )
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    link = httpserver.url_for("/products/detox-shampoo")
    queued: list[int] = []
    monkeypatch.setattr(tasks.run_page_video_watch, "delay", queued.append)
    read(fake_model, say, link)
    (old_id,) = queued
    fake_model.respond("watch_video", DEMO)
    tasks.run_page_video_watch(old_id)
    old = PageVideoWatch.objects.get()
    old_note = SystemNote.objects.get(kind=SystemNote.Kind.PAGE_VIDEOS)
    video_id = Job.objects.get().product.videos.get().pk

    stop = the_worker_stops(
        post_save,
        Product,
        when=lambda product: product.pk == old.product_id and not product.page_html_key,
    )
    with stop, pytest.raises(WorkerStopped):
        read(fake_model, say, link)

    assert Job.objects.get().product.page_html_key == old.page_key
    assert PageVideoWatch.objects.filter(pk=old_id).exists()
    assert SystemNote.objects.filter(pk=old_note.pk).exists()
    the_producer_died(session_id)
    tasks.restart_dead_producers()

    new = PageVideoWatch.objects.get()
    assert new.pk != old_id
    assert new.page_key == Job.objects.get().product.page_html_key != old.page_key
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.PAGE_VIDEOS).exists()
    tasks.run_page_video_watch(old_id)
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.PAGE_VIDEOS).exists()
    tasks.run_page_video_watch(new.pk)
    assert Job.objects.get().product.videos.get().pk == video_id
    assert SystemNote.objects.filter(kind=SystemNote.Kind.PAGE_VIDEOS).count() == 1
    assert times_paid_for("watch_video") == 1


def test_a_task_and_recovery_retire_a_watch_whose_accepted_file_has_changed(
    session_id: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    product = Product.objects.create(session=session, page_html_key="new-page.html")
    job = Job.start(session)
    old = PageVideoWatch.objects.create(
        job=job, product=product, page_key="old-page.html", players=[{"src": "old"}]
    )
    tasks.run_page_video_watch(old.pk)
    assert PageVideoWatch.objects.get().status == PageVideoWatch.Status.QUEUED
    page_video_watch.recover(worker_started=True)
    assert not PageVideoWatch.objects.exists()
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.PAGE_VIDEOS).exists()


@pytest.mark.parametrize("failed", [False, True])
def test_a_first_plan_waits_for_the_page_video(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    failed: bool,
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    entered_watch = threading.Event()
    release_watch = threading.Event()
    plan_proposed = threading.Event()

    def watch() -> dict[str, Any]:
        entered_watch.set()
        assert release_watch.wait(30)
        if failed:
            raise RuntimeError("The watcher failed.")
        return DEMO

    fake_model.answer_unscripted("watch_video", lambda _: watch())
    first_scene = free_scene_from(
        {**MIXED_SCENES[0], "shows": "The owner holds the bottle and smiles."}
    )
    arguments = free_plan_from(
        plan(
            ad=2, scenes=[first_scene], product_option=None, product_colour=None, product_photos=[1]
        )
    )

    def propose() -> Turn:
        plan_proposed.set()
        return turn(calls=[("write_plan", arguments)])

    def from_the_video() -> Turn:
        _assert_video_evidence(fake_model.turns_taken[-1].handoff.model_dump()["conversation"])
        revised = {**first_scene, "shows": "The presenter takes the lid off and shows the pump."}
        return turn(calls=[("write_plan", with_plan_detail({**arguments, "scenes": [revised]}))])

    with ThreadPoolExecutor() as pool:

        def run_in_background(watch_id: int) -> None:
            pool.submit(
                copy_context().run, closing_its_connection, tasks.run_page_video_watch, watch_id
            )

        monkeypatch.setattr(tasks.run_page_video_watch, "delay", run_in_background)
        read(fake_model, say, shampoo_page_url)
        assert entered_watch.wait(20)
        session = Session.objects.get(pk=session_id)
        first_ad = session.jobs.get()
        second_ad = Job.start(session)
        replies: list[Turn | Callable[[], Turn]] = [propose, turn(says="The plan is ready.")]
        if not failed:
            replies.insert(1, from_the_video)
        fake_model.respond("produce", *replies)
        planning = pool.submit(copy_context().run, closing_its_connection, say, "Go ahead on ad 2.")
        try:
            assert plan_proposed.wait(20)
            assert not second_ad.scenes.exists()
        finally:
            release_watch.set()
        planning.result(timeout=20)

    assert not first_ad.scenes.exists()
    [scene] = second_ad.scenes.all()
    if failed:
        assert scene.shows == first_scene["shows"]
        assert any("couldn't be watched" in text for _, text in video_warnings(api, session_id))
        assert len(results_of("write_plan")) == 1
    else:
        assert scene.shows == "The presenter takes the lid off and shows the pump."
        initial, revised = results_of("write_plan")
        assert initial.startswith("Saved 1 scene")
        assert page_video_watch.READ_THE_WATCH in initial
        assert revised.startswith("Saved 1 scene")


@pytest.mark.parametrize("worker_restarts", [False, True])
def test_a_dead_watch_is_reported_and_a_read_again_can_finish_it(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    worker_restarts: bool,
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    queued: list[int] = []
    monkeypatch.setattr(tasks.run_page_video_watch, "delay", queued.append)
    read(fake_model, say, shampoo_page_url)
    (watch_id,) = queued
    fake_model.respond("watch_video", DEMO)
    worker_stopped = the_worker_stops(
        post_save,
        ModelCall,
        when=lambda call: (
            call.purpose == "watch_video" and call.outcome == ModelCall.Outcome.SUCCEEDED
        ),
    )
    with worker_stopped, pytest.raises(WorkerStopped):
        tasks.run_page_video_watch(watch_id)

    # A process stop can strand its progress row before the context cleans up.
    StepLine.objects.create(
        session_id=session_id, action=step_lines.WATCHING_PAGE_VIDEOS, page_video_watch_id=watch_id
    )
    assert _line(api, session_id) == _step(step_lines.WATCHING_PAGE_VIDEOS)
    PageVideoWatch.objects.filter(pk=watch_id).update(
        seen_at=timezone.now()
        - timedelta(
            seconds=max(settings.STEP_DEAD_AFTER_SECONDS, settings.STEP_FAILED_AFTER_SECONDS) + 1
        )
    )
    assert _line(api, session_id) is None
    if worker_restarts:
        tasks.carry_on_after_the_worker_starts()
    else:
        tasks.fail_dead_steps()
    assert not StepLine.objects.filter(page_video_watch_id=watch_id).exists()
    assert _line(api, session_id) is None
    assert any("video watch stopped" in text for _, text in video_warnings(api, session_id))
    assert PageVideoWatch.objects.get().status == PageVideoWatch.Status.FAILED
    assert producer_turns() == 2
    read(fake_model, say, shampoo_page_url)
    assert queued == [watch_id, watch_id]
    tasks.run_page_video_watch(watch_id)
    job = Job.objects.get()
    kept = library_of(job)
    tasks.run_page_video_watch(watch_id)

    assert isinstance(kept[0].source, PagePhoto)
    assert any(isinstance(item.source, LookFrame) for item in kept)
    assert library_of(job) == kept
    assert job.product.videos.count() == 1
    assert times_paid_for("watch_video") == 1
    assert PageVideoWatch.objects.get().status == PageVideoWatch.Status.FINISHED
    assert producer_turns() == 4


def test_the_plan_carries_on_at_the_page_watchers_wait_limit(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    queued: list[int] = []
    monkeypatch.setattr(tasks.run_page_video_watch, "delay", queued.append)
    monkeypatch.setattr(page_video_watch, "_WAIT_FOR_PLAN_SECONDS", 0)
    read(fake_model, say, shampoo_page_url)
    arguments = free_plan_from(
        plan(
            scenes=[{**MIXED_SCENES[0], "shows": "The presenter shows the bottle."}],
            product_option=None,
            product_colour=None,
            product_photos=[1],
        )
    )
    fake_model.respond(
        "produce", turn(calls=[("write_plan", arguments)]), turn(says="The plan is ready.")
    )

    say("Go ahead.")

    assert Job.objects.get().scenes.count() == 1
    assert queued == [PageVideoWatch.objects.get().pk]
    assert "watch_video" not in paid_for()
    assert any("Planning continues" in text for _, text in video_warnings(api, session_id))


def test_two_videos_in_different_players_are_watched_at_once_into_moments_and_the_library(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_webm: bytes,
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", a_video(64, 96, sound=True, seconds=2), "video/mp4")
    fake_model.respond("transcribe_product_video", {"text": "Twist the lid."})
    serve(httpserver, "/cdn/videos/how-to.webm", tiny_webm, "video/webm")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    picks_videos.append(
        {
            **player(2, f"{firecrawl.shop}/cdn/videos/how-to.webm"),
            "box": 7,
            "controls": True,
            "place": "customer",
        }
    )
    # Neither answer comes until both videos are being watched: they are watched at once.
    both_asked = threading.Barrier(2, timeout=10)

    def answer(request: ModelRequest[Any]) -> dict[str, Any]:
        both_asked.wait()
        return DEMO if request.handoff.model_dump()["seconds"] < 2.5 else HOW_TO

    fake_model.answer_unscripted("watch_video", answer)

    def judge(request: ModelRequest[Any]) -> dict[str, Any]:
        assert all(not isinstance(item.source, LookFrame) for item in library_of(Job.objects.get()))
        return {
            "stills": [
                {
                    "still": number,
                    "overlays": [],
                    "split_screen": False,
                    "product_seen": "clear" if number == 1 else "small",
                    "product_width": 70 if number == 1 else 30,
                }
                for number in range(1, len(request.images) + 1)
            ]
        }

    fake_model.answer_unscripted("find_frame_words", judge)
    read(fake_model, say, shampoo_page_url)

    assert any(request.purpose == "find_frame_words" for request in fake_model.asked)

    job = Job.objects.get()
    demo, how_to = job.product.videos.order_by("position")
    assert (demo.place, how_to.place) == ("gallery", "customer")
    assert paid_for().count("watch_video") == 2
    assert "read_video" not in paid_for()
    transcription = ModelCall.objects.get(purpose="transcribe_product_video")
    assert transcription.cost_usd == Decimal("0.000123")
    watched_demo = ModelCall.objects.get(
        purpose="watch_video", handoff__transcript="Twist the lid."
    )
    assert transcription.pk < watched_demo.pk
    (demo_request,) = [
        request
        for request in fake_model.asked
        if request.purpose == "watch_video"
        and request.handoff.model_dump()["transcript"] == "Twist the lid."
    ]
    assert demo_request.model == "gpt-6.2-sol"
    assert [image.label for image in demo_request.images] == [
        "Frames at 0 s, 0.2 s, 0.4 s, 0.6 s, left to right",
        "Frames at 0.8 s, 1 s, 1.2 s, 1.4 s, left to right",
        "Frames at 1.6 s, 1.8 s, left to right",
    ]
    with PIL.Image.open(io.BytesIO(demo_request.images[0].data)) as sheet:
        assert sheet.size == (256, 96)
    # Each video's moments, numbered from 1 in time order, with the watcher's seconds.
    demo_watch, how_to_watch = watch_of(demo), watch_of(how_to)
    assert demo_watch is not None and how_to_watch is not None
    assert [(m.number, m.start, m.end, m.happens) for m in demo_watch.moments] == [
        (1, 0.0, 1.0, "The lid comes off."),
        (2, 1.0, 2.0, "The lid is put back on."),
    ]
    assert [(m.number, m.start, m.end) for m in how_to_watch.moments] == [(1, 0.0, 3.0)]
    assert (demo_watch.colour, how_to_watch.colour) == ("black", "green")
    assert demo.transcript == demo_watch.transcript == "Twist the lid."
    assert [word.text for word in demo_watch.transcript_words] == ["Twist", "the", "lid."]
    assert [(word.start, word.end) for word in demo_watch.transcript_words] == [
        (0.0, 0.5),
        (0.5, 1.0),
        (1.0, 1.5),
    ]
    assert how_to.transcript == how_to_watch.transcript == ""
    assert how_to_watch.transcript_words == []
    # Each look frame is in the library with its video and second and the photo's fields,
    # pulled from the video file at its full size.
    frames = [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    # The page's photos are numbered first, so a page photo is Image 1, then the look frames.
    library = library_of(job)
    assert isinstance(library[0].source, PagePhoto)
    assert not library_items.from_customer(library[0])
    assert [item.number for item in frames] == [len(library) - 1, len(library)]
    assert [library_items.from_customer(item) for item in frames] == [False, True]
    assert "From a customer's video 2 on the shop's page" in library_items.library_line(frames[1])
    assert [
        (item.source.video, item.kind, item.side, item.alone, item.label)
        for item in frames
        if isinstance(item.source, LookFrame)
    ] == [
        (1, "state", "front", "yes", "The bottle, lid off, pump showing."),
        (2, "in-use", "none", "no", "The shampoo lathered in wet hair."),
    ]
    assert [item.words.product_width for item in frames if item.words] == [70, 70]
    assert [picture_of(item.file).size for item in frames] == [(64, 96), (96, 64)]
    first, second = (item.pixel_note for item in frames)
    detail_note = r"(?:, real detail of about \d+ px)?"
    assert re.fullmatch(rf"64 x 96 px{detail_note}", first), first
    assert re.fullmatch(rf"96 x 64 px{detail_note}", second), second
    # Each saved still comes from the look frame's search window, and the saved watch
    # points to the chosen frame at its own time rather than the watcher's requested time.
    first_source, second_source = (item.source for item in frames)
    assert isinstance(first_source, LookFrame) and isinstance(second_source, LookFrame)
    assert 0 <= first_source.second < 1
    assert 1.5 <= second_source.second <= 2.5
    assert demo_watch.look_frames == [first_source.second]
    assert how_to_watch.look_frames == [second_source.second]
    # The Producer reads the transcript with the page and can find the look frames in the library.
    transcripts = list(
        job.product.videos.exclude(transcript="").values_list("transcript", flat=True)
    )
    assert transcripts == ["Twist the lid."]
    (page_shown,) = given_tool("read_page")
    assert "Twist the lid." in page_shown["result"]
    pictures = job.product.photos.exclude(from_video=None).order_by("position")
    assert [(p.from_video_id, p.at_second, p.note) for p in pictures] == [
        (demo.pk, first_source.second, "The bottle, lid off, pump showing."),
        (how_to.pk, second_source.second, "The shampoo lathered in wet hair."),
    ]
    assert [file_store.read(p.file) for p in pictures] == [
        file_store.read(item.file) for item in frames
    ]
    assert [p.pixel_note for p in pictures] == [first, second]


def test_a_long_video_is_watched_in_parts_with_their_own_words_and_merged_without_a_gap(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    serve(httpserver, "/cdn/videos/long.mp4", a_video(32, 32, sound=True, seconds=42), "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/long.mp4"))
    fake_model.respond(
        "transcribe_product_video",
        {
            "text": "Before. Boundary. After.",
            "words": [
                {"text": "Before.", "start": 0.5, "end": 1.0},
                {"text": "Boundary.", "start": 39.8, "end": 40.2},
                {"text": "After.", "start": 40.3, "end": 40.7},
            ],
        },
    )
    fake_model.respond(
        "watch_video",
        watched(
            moments=[
                moment(0, 15, "Unwraps the bottle."),
                moment(15, 30, "Opens it."),
                moment(30, 40.4, "Presses the pump."),
            ],
            look_frames=[look_frame(40.2, "Outside the first part.")],
        ),
        watched(
            moments=[moment(0, 2, "Shows the result.")],
            look_frames=[look_frame(0.4, "The result.")],
        ),
    )

    read(fake_model, say, shampoo_page_url)

    first, second = [request for request in fake_model.asked if request.purpose == "watch_video"]
    assert [len(request.images) for request in (first, second)] == [50, 3]
    assert [request.handoff.model_dump()["part"] for request in (first, second)] == [
        {"start": 0.0, "end": 40.0, "of_seconds": 42.0},
        {"start": 40.0, "end": 42.0, "of_seconds": 42.0},
    ]
    assert [request.handoff.model_dump()["transcript"] for request in (first, second)] == [
        "Before. Boundary.",
        "After.",
    ]
    assert second.images[0].label == "Frames at 0 s, 0.2 s, 0.4 s, 0.6 s, left to right"
    see = watch_of(Job.objects.get().product.videos.get())
    assert see is not None
    assert [(m.start, m.end) for m in see.moments] == [(0, 15), (15, 30), (30, 40), (40, 42)]
    assert any(40 <= second < 41 for second in see.look_frames)
    assert see.transcript == "Before. Boundary. After."
    assert [word.start for word in see.transcript_words] == [0.5, 39.8, 40.3]


def test_a_ten_minute_page_video_is_watched_whole_at_one_still_a_second(
    fake_model: FakeModel,
    session_id: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    film = made_video(
        tmp_path_factory, "demo.mp4", "color=size=32x32:rate=1", "-t", "600", "-pix_fmt", "yuv420p"
    )
    session = Session.objects.get(pk=session_id)
    product = Product.objects.create(session=session, product_url="https://shop.example/mug")
    job = Job.objects.create(session=session, product=product)
    video = product.videos.create(
        position=1,
        kind=ProductVideo.Kind.VIDEO,
        source_url="https://shop.example/demo.mp4",
        file=file_store.save("demo.mp4", film),
        duration=600,
    )
    fake_model.respond(
        "watch_video",
        watched(),
        watched(),
        watched(moments=[moment(196, 200, "Shows the result.")]),
    )

    assert watcher.watch_videos(job, "A mug", only=[video]) == []

    parts = [request for request in fake_model.asked if request.purpose == "watch_video"]
    assert [request.handoff.model_dump()["part"] for request in parts] == [
        {"start": 0.0, "end": 200.0, "of_seconds": 600.0},
        {"start": 200.0, "end": 400.0, "of_seconds": 600.0},
        {"start": 400.0, "end": 600.0, "of_seconds": 600.0},
    ]
    assert [len(request.images) for request in parts] == [50, 50, 50]
    assert parts[-1].images[-1].label == "Frames at 196 s, 197 s, 198 s, 199 s, left to right"
    video.refresh_from_db()
    see = watch_of(video)
    assert see is not None
    assert [(moment.start, moment.end) for moment in see.moments] == [(596, 600)]


@pytest.mark.parametrize("transcription_failed", [False, True], ids=["no speech", "provider fails"])
def test_a_video_without_a_transcript_is_still_watched(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    api: APIClient,
    session_id: str,
    transcription_failed: bool,
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", a_video(64, 96, sound=True, seconds=2), "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    fake_model.respond(
        "transcribe_product_video",
        RuntimeError("Transcription unavailable.") if transcription_failed else {"text": ""},
    )

    read(fake_model, say, shampoo_page_url)

    video = Job.objects.get().product.videos.get()
    watch = watch_of(video)
    assert watch is not None and watch.transcript_words == []
    assert video.transcript == watch.transcript == ""
    (call,) = ModelCall.objects.filter(purpose="watch_video")
    assert call.handoff["transcript"] == ""
    if transcription_failed:
        assert any("couldn't be transcribed" in text for _, text in video_warnings(api, session_id))
    else:
        assert video_warnings(api, session_id) == []
        assert "transcribe_product_video" in paid_for()


def test_the_watcher_is_handed_the_page_and_the_videos_length(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))

    read(fake_model, say, shampoo_page_url)

    (call,) = ModelCall.objects.filter(purpose="watch_video")
    assert call.handoff["product_url"] == Job.objects.get().product.product_url
    assert "Detox" in call.handoff["page_text"]
    assert call.handoff["seconds"] == pytest.approx(2.0, abs=0.1)
    assert call.video == ""
    assert call.images


def test_the_watcher_labels_delayed_frames_and_accepts_an_exactly_15_second_moment(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    delayed = made_video(
        tmp_path_factory,
        "delayed.mp4",
        "color=c=red:size=32x32:rate=25:duration=16",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=18",
        "-filter:v",
        "setpts=PTS+2/TB",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "yuv420p",
    )
    serve(httpserver, "/cdn/videos/delayed.mp4", delayed, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/delayed.mp4"))
    fake_model.respond("watch_video", watched(moments=[moment(2.1, 17.1, "Unwraps the bottle.")]))

    read(fake_model, say, shampoo_page_url)

    (request,) = [request for request in fake_model.asked if request.purpose == "watch_video"]
    assert request.images[0].label == "Frames at 2 s, 2.2 s, 2.4 s, 2.6 s, left to right"
    see = watch_of(Job.objects.get().product.videos.get())
    assert see is not None
    assert [(m.start, m.end) for m in see.moments] == [(2.1, 17.1)]


@pytest.mark.parametrize(
    "refused",
    [
        watched(moments=[moment(0.0, 20.0, "The whole routine, start to finish.")]),
        watched(moments=[moment(20.0, 30.0, "Past the end of the video.")]),
        watched(moments=[moment(24.0, 24.5, "Starts at the end of the video.")]),
        watched(look_frames=[look_frame(25.5, "Past the end of the video.")]),
    ],
    ids=[
        "a 20 s moment",
        "a moment past the end",
        "a moment starting at the end",
        "a look frame past the end",
    ],
)
def test_an_answer_the_schema_refuses_is_asked_again_once(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    long_mp4: bytes,
    refused: dict[str, Any],
) -> None:
    serve(httpserver, "/cdn/videos/routine.mp4", long_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    split = watched(
        moments=[moment(0.0, 12.0, "The cap comes off."), moment(12.0, 20.0, "It is used.")]
    )
    fake_model.respond("watch_video", refused, split)

    read(fake_model, say, shampoo_page_url)

    calls = list(ModelCall.objects.filter(purpose="watch_video").order_by("id"))
    assert [call.outcome for call in calls] == ["failed", "succeeded"]
    assert "AnswerBrokeItsRules" in calls[0].error
    (video,) = Job.objects.get().product.videos.all()
    watch = watch_of(video)
    assert watch is not None
    assert [(m.start, m.end) for m in watch.moments] == [(0.0, 12.0), (12.0, 20.0)]


def test_a_video_the_watcher_cant_answer_for_twice_is_told_in_red_and_the_page_is_read(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    long_mp4: bytes,
) -> None:
    serve(httpserver, "/cdn/videos/routine.mp4", long_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    too_long = watched(moments=[moment(0.0, 20.0, "The whole routine.")])
    fake_model.respond("watch_video", too_long, too_long)

    read(fake_model, say, shampoo_page_url)

    assert paid_for().count("watch_video") == 2
    job = Job.objects.get()
    (video,) = job.product.videos.all()
    assert video.watched is None
    assert video.transcript == ""
    # No look frame entered the library.
    assert not [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    (result,) = results_of("read_page")
    assert "Kept 1 product photo." in result
    assert "The product's video 1 couldn't be watched (" in watch_news()
    assert video_warnings(api, session_id) == [
        (
            "problem",
            "Your page's video 1 couldn't be watched, so the ad is planned without it.",
        )
    ]
    assert any("video 1 couldn't be watched" in warning["text"] for warning in warnings_for_ad(job))


@pytest.mark.parametrize("page_photo", [True, False], ids=["with-photo", "video-only"])
def test_a_video_that_doesnt_show_this_product_is_thrown_out_with_a_grey_notice(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    page_photo: bool,
) -> None:
    if not page_photo:
        _pick_only_videos(monkeypatch)
    serve(httpserver, "/cdn/videos/other.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/other.mp4"))
    fake_model.respond(
        "watch_video",
        watched(
            shows_this_product=False,
            moments=[moment(0.0, 1.0, "Another product is poured.")],
            look_frames=[look_frame(0.5, "Another product's bottle.")],
        ),
    )

    read(fake_model, say, shampoo_page_url)

    job = Job.objects.get()
    (video,) = job.product.videos.all()
    assert watch_of(video) is None
    assert video.thrown_out
    # No look frame entered the library.
    assert not [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    assert not job.product.photos.exclude(from_video=None).exists()
    assert not job.product.videos.exclude(transcript="").exists()
    assert video_warnings(api, session_id) == [
        ("info", "Your page's video 1 doesn't show this product, so it is left out of the ad.")
    ]
    assert "The product's video 1 doesn't show this product: left out." in watch_news()
    asked = recorded(api, session_id, kind=NO_PRODUCT_PHOTO.name)
    assert len(asked) == (0 if page_photo else 1)
    assert ("ask the shop owner to attach" in watch_news()) is not page_photo


@pytest.mark.parametrize(
    ("duration", "page_rate"), [(100, 5), (180, 5), (181, 1), (1_200, 1), (1_201, 1)]
)
def test_page_and_owner_video_watch_limits(duration: int, page_rate: int) -> None:
    page_video = ProductVideo(source_url="https://example.com/demo.mp4", duration=duration)
    owner_video = ProductVideo(duration=duration)

    assert watcher.most_seconds(page_video) == 1_200
    assert watcher.most_seconds(owner_video) == 180
    assert watcher.stills_per_second(page_video, duration) == page_rate
    assert watcher.stills_per_second(owner_video, duration) == 5


def test_a_page_video_over_twenty_minutes_is_left_out_with_the_limit_in_the_notice(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    over_limit = made_video(
        tmp_path_factory,
        "over-limit.mp4",
        "color=size=32x32:rate=1",
        "-t",
        "1201",
        "-pix_fmt",
        "yuv420p",
    )
    serve(httpserver, "/cdn/videos/short.mp4", tiny_mp4, "video/mp4")
    serve(httpserver, "/cdn/videos/film.mp4", over_limit, "video/mp4")
    film = f"{firecrawl.shop}/cdn/videos/film.mp4"
    picks_videos += [player(1, f"{firecrawl.shop}/cdn/videos/short.mp4"), player(2, film)]

    read(fake_model, say, shampoo_page_url)

    assert paid_for().count("watch_video") == 1
    short, long = Job.objects.get().product.videos.order_by("position")
    assert watch_of(short) is not None
    assert long.watched is None
    assert long.thrown_out
    told = video_warnings(api, session_id)
    assert told == [
        (
            "info",
            f"Your page's video 2 ({film}) is 1201 s long, over the 1200 s the app watches, "
            "so it is left out of the ad.",
        )
    ]
    assert "The product's video 2 is 1201 s long, over the 1200 s" in watch_news()


@pytest.mark.parametrize("watch_fails", [False, True], ids=["watched", "watch failed"])
def test_a_page_read_again_reuses_its_videos_transcripts(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_webm: bytes,
    watch_fails: bool,
) -> None:
    # The page's photo can't be used, so the page isn't kept and is read again when asked.
    httpserver.expect_request(SHAMPOO_PHOTO_PATH).respond_with_data(
        "<html>Gone</html>", content_type="text/html"
    )
    serve(httpserver, "/cdn/videos/demo.mp4", a_video(64, 96, sound=True, seconds=2), "video/mp4")
    serve(httpserver, "/cdn/videos/other.webm", tiny_webm, "video/webm")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    picks_videos.append(player(2, f"{firecrawl.shop}/cdn/videos/other.webm"))
    fake_model.respond("transcribe_product_video", {"text": "Twist the lid."})
    fail_once = watch_fails

    def watch(request: ModelRequest[Any]) -> dict[str, Any]:
        nonlocal fail_once
        if request.handoff.model_dump()["seconds"] >= 2.5:
            return watched(shows_this_product=False)
        if fail_once:
            fail_once = False
            raise RuntimeError("The watch failed after transcription.")
        return DEMO

    fake_model.answer_unscripted("watch_video", watch)
    link = httpserver.url_for("/products/detox-shampoo")

    read(fake_model, say, link, times=2)

    assert paid_for().count("watch_video") == (3 if watch_fails else 2)
    assert paid_for().count("transcribe_product_video") == 1
    job = Job.objects.get()
    video = job.product.videos.get(position=1)
    assert video.transcript == "Twist the lid."
    saved = watch_of(video)
    assert saved is not None and saved.look_frames
    items = library_of(job)
    seconds = [
        item.source.second
        for item in items
        if isinstance(item.source, LookFrame) and item.source.video == video.position
    ]
    assert seconds == saved.look_frames
    assert len(items) == len(set(seconds))
    saved_photos = job.product.photos.exclude(from_video=None).order_by("at_second")
    assert [(photo.at_second, file_store.read(photo.file)) for photo in saved_photos] == [
        (second, file_store.read(item.file)) for second, item in zip(seconds, items, strict=True)
    ]


def test_replacing_a_page_without_a_photo_leaves_its_video_evidence_behind(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
) -> None:
    httpserver.expect_request(SHAMPOO_PHOTO_PATH).respond_with_data(
        "<html>Gone</html>", content_type="text/html"
    )
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    fake_model.respond("watch_video", DEMO)
    first = httpserver.url_for("/products/detox-shampoo")
    read(fake_model, say, first)
    job = Job.objects.get()
    assert not job.product.photos.filter(from_video=None).exists()
    assert "The lid comes off." in watch_news()
    assert job.product.library.exists()

    picks_videos.clear()
    other = httpserver.url_for("/products/replacement")
    read(fake_model, say, other)
    job.refresh_from_db()

    assert job.product.product_url == other
    assert not job.product.videos.exists()
    assert not job.product.library.exists()
    assert "The lid comes off." not in watch_news()


def test_a_look_frame_and_a_moment_at_the_videos_last_second_are_kept_at_its_end(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    # Watched a frame a second, the 2 s video's last moment and frame are given as second 3
    # and second 2, where no frame is left to pull.
    fake_model.respond(
        "watch_video",
        watched(
            moments=[moment(1.0, 3.0, "The serum is smoothed in.")],
            look_frames=[look_frame(2.0, "The result on the skin.", kind="result", side="none")],
        ),
    )

    read(fake_model, say, shampoo_page_url)

    assert "Kept 1 product photo." in results_of("read_page")[0]
    job = Job.objects.get()
    (video,) = job.product.videos.all()
    watch = watch_of(video)
    assert watch is not None
    duration = video.duration or 0
    assert [(m.start, m.end) for m in watch.moments] == [(1.0, duration)]
    (look,) = [
        item
        for item in library_of(job)
        if isinstance(item.source, LookFrame) and item.label == "The result on the skin."
    ]
    assert isinstance(look.source, LookFrame)
    # The sharpest still near the endpoint is a real frame inside the final half-second.
    assert duration - 0.5 <= look.source.second < duration
    assert picture_of(look.file).size == (64, 96)


def test_a_watched_video_whose_keeping_fails_keeps_nothing_and_is_told_in_red(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
) -> None:
    serve(httpserver, "/cdn/videos/demo.mp4", tiny_mp4, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/demo.mp4"))
    fake_model.respond("watch_video", DEMO)
    # The video picture's own face note fails, after its look frame entered the library.
    fake_model.respond("note_face", RuntimeError("the face note failed"))

    read(fake_model, say, shampoo_page_url)

    assert "Kept 1 product photo." in results_of("read_page")[0]
    job = Job.objects.get()
    (video,) = job.product.videos.all()
    # Nothing kept, so the next read of the page watches it again.
    assert video.watched is None and video.transcript == ""
    # No look frame entered the library.
    assert not [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    assert not job.product.photos.exclude(from_video=None).exists()
    assert (
        "problem",
        "Your page's video 1 couldn't be watched, so the ad is planned without it.",
    ) in video_warnings(api, session_id)
