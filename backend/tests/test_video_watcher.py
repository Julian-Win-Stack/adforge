"""The watcher: every page video with a file is watched by the video model, all at once, as
the page is read. It writes the video's moments (one action each, at most the video API's
longest piece), a look frame per product state, and the product's colour. The transcriber
writes what is said before the watch. The moments are kept on the video, the look frames
are pulled with ffmpeg into the library, and
the planner keeps getting the transcript and the video pictures as before. Driven through the
chat from the shop owner's link, with the picker's picked players set by the test and the
watcher faked at the gateway; ffmpeg real on tiny files."""

import io
import subprocess
import threading
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import PIL.Image
import pytest
from django.conf import settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import ModelRequest
from jobs import product_videos
from jobs.library import LookFrame, PagePhoto, library_of, watch_of
from jobs.library_sheets import sheets_of
from jobs.models import Job
from jobs.work import plan_handoff

from .conftest import SHAMPOO_PHOTO_PATH, FakeFirecrawl, a_video, paid_for, recorded, results_of
from .test_producer_page import notices
from .test_producer_sees_the_page import given_tool
from .test_product_videos import picks_videos, player, read, tiny_mp4  # noqa: F401


def video_warnings(api: APIClient, session_id: str) -> list[tuple[str, str]]:
    """What is recorded about the page's videos, as (level, text): it is the developer's to
    know, so none of it is in the shop owner's chat (spec #272)."""
    told = [warning for warning in recorded(api, session_id) if "video" in warning[1]]
    assert not [notice for notice in notices(api, session_id) if notice in told]
    return told


pytestmark = [pytest.mark.django_db(transaction=True)]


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
        {**player(2, f"{firecrawl.shop}/cdn/videos/how-to.webm"), "box": 7, "controls": True}
    )
    # Neither answer comes until both videos are being watched: they are watched at once.
    both_asked = threading.Barrier(2, timeout=10)

    def answer(request: ModelRequest[Any]) -> dict[str, Any]:
        both_asked.wait()
        return DEMO if request.handoff.model_dump()["seconds"] < 2.5 else HOW_TO

    fake_model.answer_unscripted("watch_video", answer)

    read(fake_model, say, shampoo_page_url)

    job = Job.objects.get()
    demo, how_to = job.videos.order_by("position")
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
    assert [item.number for item in frames] == [len(library) - 1, len(library)]
    assert [
        (item.source.video, item.source.second, item.kind, item.side, item.alone, item.label)
        for item in frames
        if isinstance(item.source, LookFrame)
    ] == [
        (1, 0.5, "state", "front", "yes", "The bottle, lid off, pump showing."),
        (2, 2.0, "in-use", "none", "no", "The shampoo lathered in wet hair."),
    ]
    assert [picture_of(item.file).size for item in frames] == [(64, 96), (96, 64)]
    first, second = (item.pixel_note for item in frames)
    assert first.startswith("64 x 96 px, ")
    assert second.startswith("96 x 64 px, ")
    assert all(note.endswith(("sharp", "soft")) for note in (first, second))
    # The frame at the look frame's own second, not the video's opening.
    pulled = file_store.read(frames[0].file)
    assert [pulled] == product_videos.frames_of(demo, [0.5])
    assert product_videos.frames_of(demo, [0.5]) != product_videos.frames_of(demo, [0.0])
    # The planner still gets both through the old fields: the transcripts and the video
    # pictures, which are the look frames.
    handoff = plan_handoff(job, "", sheets_of(job))
    assert handoff.video_transcripts == ["Twist the lid."]
    (page_shown,) = given_tool("read_page")
    assert "Twist the lid." in page_shown["result"]
    pictures = job.photos.exclude(from_video=None).order_by("position")
    assert [(p.from_video_id, p.at_second, p.note) for p in pictures] == [
        (demo.pk, 0.5, "The bottle, lid off, pump showing."),
        (how_to.pk, 2.0, "The shampoo lathered in wet hair."),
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
    see = watch_of(Job.objects.get().videos.get())
    assert see is not None
    assert [(m.start, m.end) for m in see.moments] == [(0, 15), (15, 30), (30, 40), (40, 42)]
    assert see.look_frames == [40.4]
    assert see.transcript == "Before. Boundary. After."
    assert [word.start for word in see.transcript_words] == [0.5, 39.8, 40.3]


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

    video = Job.objects.get().videos.get()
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
    assert call.handoff["product_url"] == Job.objects.get().product_url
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
    see = watch_of(Job.objects.get().videos.get())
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
    (video,) = Job.objects.get().videos.all()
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
    (video,) = job.videos.all()
    assert video.watched is None
    assert video.transcript == ""
    # No look frame entered the library.
    assert not [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    (result,) = results_of("read_page")
    assert "Kept 1 product photo." in result
    assert "The product's video 1 couldn't be watched (" in result
    assert video_warnings(api, session_id) == [
        (
            "problem",
            "Your page's video 1 couldn't be watched, so the ad is planned without it.",
        )
    ]
    assert any("video 1 couldn't be watched" in warning["text"] for warning in job.warnings)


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
) -> None:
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
    (video,) = job.videos.all()
    assert watch_of(video) is None
    assert video.thrown_out
    # No look frame entered the library.
    assert not [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    assert not job.photos.exclude(from_video=None).exists()
    assert plan_handoff(job, "", sheets_of(job)).video_transcripts == []
    assert video_warnings(api, session_id) == [
        ("info", "Your page's video 1 doesn't show this product, so it is left out of the ad.")
    ]
    assert (
        "The product's video 1 doesn't show this product: left out." in (results_of("read_page")[0])
    )


def test_a_video_over_three_minutes_isnt_watched_and_the_owner_is_told_which(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
    long_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The cap scaled down so a tiny file stands in for a long video: 3 minutes is 180 s.
    assert settings.WATCH_VIDEO_MOST_SECONDS == 180
    monkeypatch.setattr(settings, "WATCH_VIDEO_MOST_SECONDS", 10)
    serve(httpserver, "/cdn/videos/short.mp4", tiny_mp4, "video/mp4")
    serve(httpserver, "/cdn/videos/film.mp4", long_mp4, "video/mp4")
    film = f"{firecrawl.shop}/cdn/videos/film.mp4"
    picks_videos += [player(1, f"{firecrawl.shop}/cdn/videos/short.mp4"), player(2, film)]

    read(fake_model, say, shampoo_page_url)

    assert paid_for().count("watch_video") == 1
    short, long = Job.objects.get().videos.order_by("position")
    assert watch_of(short) is not None
    assert long.watched is None
    assert long.thrown_out
    told = video_warnings(api, session_id)
    assert told == [
        (
            "info",
            f"Your page's video 2 ({film}) is 24 s long, over the 10 s the app watches, so it "
            "is left out of the ad.",
        )
    ]
    assert "The product's video 2 is 24 s long, over the 10 s" in results_of("read_page")[0]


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
    assert job.videos.get(position=1).transcript == "Twist the lid."
    assert job.library.count() == 1
    assert job.photos.exclude(from_video=None).count() == 1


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
    (video,) = job.videos.all()
    watch = watch_of(video)
    assert watch is not None
    duration = video.duration or 0
    assert [(m.start, m.end) for m in watch.moments] == [(1.0, duration)]
    (item,) = [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    assert isinstance(item.source, LookFrame)
    # Pulled half a second before the end, where the last frames are.
    assert item.source.second == pytest.approx(duration - 0.5)
    assert picture_of(item.file).size == (64, 96)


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
    (video,) = job.videos.all()
    # Nothing kept, so the next read of the page watches it again.
    assert video.watched is None and video.transcript == ""
    # No look frame entered the library.
    assert not [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    assert not job.photos.exclude(from_video=None).exists()
    assert (
        "problem",
        "Your page's video 1 couldn't be watched, so the ad is planned without it.",
    ) in video_warnings(api, session_id)
