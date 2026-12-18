"""Watch refusals through the chat with real frame sheets and a faked model.

The watcher finds refused sheets by halving. It records the unseen seconds and watches
the contiguous ranges left, with their own transcript words.
"""

import io
import wave
from collections.abc import Callable
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents import tasks
from agents.page_video_watch import WATCHING
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter, ModelRequest
from jobs.library import LookFrame, library_of, watch_of
from jobs.models import Job
from jobs.notices import PAGE_VIDEO, warnings_for_ad

from .conftest import (
    FakeFirecrawl,
    a_video,
    given_to_the_producer,
    paid_for,
    producer_turns,
    recorded,
)
from .test_producer_page import notices
from .test_producer_sees_the_page import given_tool
from .test_product_videos import picks_videos, player, read  # noqa: F401
from .test_video_watcher import look_frame, made_video, moment, serve, watched

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture(scope="module")
def half_minute() -> bytes:
    """A real 30-second video, 32 by 32 px, with a tone for its sound."""
    return a_video(32, 32, sound=True, seconds=30)


@pytest.fixture(scope="module")
def two_audio_tracks(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return made_video(
        tmp_path_factory,
        "two-tracks.mp4",
        "testsrc=size=32x32:rate=10:duration=30",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=16000:cl=mono:d=30",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=30",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map",
        "2:a:0",
        "-disposition:a:0",
        "0",
        "-disposition:a:1",
        "default",
        "-pix_fmt",
        "yuv420p",
    )


@pytest.fixture(scope="module")
def minute() -> bytes:
    """A real 60-second video, 32 by 32 px, with a tone for its sound."""
    return a_video(32, 32, sound=True, seconds=60)


def seconds_of(request: ModelRequest[Any]) -> tuple[float, float]:
    """Which seconds of the page's video a watch or a probe was sent."""
    handoff = request.handoff.model_dump()
    part = handoff.get("part")
    return (part["start"], part["end"]) if part else (0.0, handoff["seconds"])


def refusing(
    bad: Callable[[float, float], bool], answer: Callable[[float, float], dict[str, Any]]
) -> tuple[Callable[[Any], dict[str, Any]], Callable[[Any], dict[str, Any]]]:
    """A fake watcher and its probe, refusing any seconds `bad` says, with or without sound;
    a watch it lets through is answered with what `answer` gives for its seconds."""

    def watch(request: ModelRequest[Any]) -> dict[str, Any]:
        start, end = seconds_of(request)
        if bad(start, end):
            raise BlockedBySafetyFilter("The video was blocked: PROHIBITED_CONTENT.")
        return answer(start, end)

    def probe(request: ModelRequest[Any]) -> dict[str, Any]:
        start, end = seconds_of(request)
        if bad(start, end):
            raise BlockedBySafetyFilter("The video was blocked: PROHIBITED_CONTENT.")
        return {"word": "bottle"}

    return watch, probe


def overlapping(*spans: tuple[float, float]) -> Callable[[float, float], bool]:
    return lambda start, end: any(start < to and end > since for since, to in spans)


def watcher_requests(fake_model: FakeModel) -> list[ModelRequest[Any]]:
    return [
        request for request in fake_model.asked if request.purpose in {"watch_video", "probe_video"}
    ]


def watcher_calls() -> list[str]:
    """The watcher's paid calls, its watches and its probes, oldest first."""
    return [purpose for purpose in paid_for() if purpose in {"watch_video", "probe_video"}]


def video_notices(api: APIClient, session_id: str) -> list[tuple[str, str]]:
    """What is recorded about the page's videos: it is the developer's to know, so none of
    it is in the shop owner's chat (spec #272)."""
    told = recorded(api, session_id, kind=PAGE_VIDEO.name)
    assert not [notice for notice in notices(api, session_id) if notice in told]
    return told


def watch_evidence(turn_number: int) -> str:
    """The background watch's result on an actual Producer turn."""
    [note] = [
        part
        for part in given_to_the_producer(turn_number)
        if part["kind"] == "step_finished"
        and "Finished watching the page's videos." in part["text"]
    ]
    return str(note["text"])


@pytest.fixture
def read_then_watch(
    fake_model: FakeModel,
    say: Callable[..., None],
    shampoo_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], str]:
    queued: list[int] = []
    monkeypatch.setattr(tasks.run_page_video_watch, "delay", queued.append)

    def read_first() -> str:
        read(fake_model, say, shampoo_page_url)
        assert producer_turns() == 2
        immediate = str(given_tool("read_page")[0]["result"])
        assert WATCHING in immediate

        [watch_id] = set(queued)
        tasks.run_page_video_watch(watch_id)
        assert producer_turns() == 2  # The watch didn't wake the Producer.
        return immediate

    return read_first


def ask_about_watch(fake_model: FakeModel, say: Callable[..., None]) -> str:
    fake_model.respond("produce", turn(says="I have the video notes."))
    say("What was in the video?")
    assert producer_turns() == 3
    return watch_evidence(3)


def test_seconds_the_filter_refuses_are_dropped_and_the_rest_is_watched_in_its_own_seconds(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    read_then_watch: Callable[[], str],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    two_audio_tracks: bytes,
) -> None:
    serve(httpserver, "/cdn/videos/routine.mp4", two_audio_tracks, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    parts = {
        # The first part's last action runs on past its edge: it ends at the edge.
        (0.0, 10.4): watched(
            moments=[moment(0.0, 4.0, "The cap comes off."), moment(4.0, 10.5, "It is poured.")],
            look_frames=[
                look_frame(2.0, "The bottle, cap off."),
                look_frame(10.4, "The bottle, poured."),
            ],
            colour="black",
        ),
        (11.2, 30.0): watched(
            moments=[moment(6.0, 18.8, "It is rinsed off."), moment(0.0, 6.0, "It is rubbed in.")],
            look_frames=[
                look_frame(3.0, "The lather in wet hair.", kind="in-use", side="none", alone="no"),
                # Past this part's end, which is the video's: its last frame.
                look_frame(19.4, "The rinsed hair."),
            ],
            colour="green",
        ),
    }
    fake_model.respond(
        "transcribe_product_video",
        {
            "text": "開ける。外す。すすぐ！",
            "words": [
                {"text": "開け", "start": 1.0, "end": 1.4},
                {"text": "る", "start": 1.4, "end": 1.5},
                {"text": "。", "start": 1.5, "end": 1.8},
                {"text": "外す", "start": 10.6, "end": 10.9},
                {"text": "。", "start": 10.9, "end": 11.0},
                {"text": "すすぐ", "start": 21.0, "end": 21.5},
                {"text": "！", "start": 21.5, "end": 22.0},
            ],
        },
    )
    watch, probe = refusing(overlapping((10.4, 11.2)), lambda start, end: parts[(start, end)])
    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted("probe_video", probe)

    immediate = read_then_watch()

    # Only the audible default track goes to transcription. GPT sees time-labelled pictures.
    (audio,) = fake_model.transcribed
    with wave.open(io.BytesIO(audio)) as wav:
        assert any(wav.readframes(4000))

    job = Job.objects.get()
    (video,) = job.product.videos.all()
    watches = [
        request for request in watcher_requests(fake_model) if request.purpose == "watch_video"
    ]
    assert [seconds_of(request) for request in watches[-2:]] == [(0.0, 10.4), (11.2, 30.0)]
    assert [request.handoff.model_dump()["transcript"] for request in watches[-2:]] == [
        "開ける。",
        "すすぐ！",
    ]
    assert watches[-1].images[0].label == "Frames at 0 s, 0.2 s, 0.4 s, 0.6 s, left to right"
    seen = watch_of(video)
    assert seen is not None
    assert [(m.number, m.start, m.end, m.happens) for m in seen.moments] == [
        (1, 0.0, 4.0, "The cap comes off."),
        (2, 4.0, 10.4, "It is poured."),
        (3, 11.2, 17.2, "It is rubbed in."),
        (4, 17.2, 30.0, "It is rinsed off."),
    ]
    # Every kept still came from an accepted sample, even when code chose a new moment still
    # or skipped a look-alike. The look frame on the first part's edge was never shown.
    assert seen.look_frames
    assert all(
        (0 <= second < 10.4 or 11.2 <= second < 30)
        and second == pytest.approx(round(second * 5) / 5)
        for second in seen.look_frames
    )
    # The colour of the most seconds; what is said, joined in time order.
    assert seen.colour == "green"
    assert seen.transcript == "開ける。すすぐ！"
    assert [word.start for word in seen.transcript_words] == [1.0, 1.4, 1.5, 21.0, 21.5]
    assert video.transcript == "開ける。すすぐ！"
    frames = [item.source for item in library_of(job) if isinstance(item.source, LookFrame)]
    assert [(frame.video, frame.second) for frame in frames] == [
        (1, second) for second in seen.look_frames
    ]
    # The refusal is kept with the watch: why, what was dropped and how many probes it took.
    assert seen.refused is not None
    assert seen.refused.reason == "pictures"
    assert 0 < seen.refused.probes <= 16
    assert [(span.start, span.end) for span in seen.refused.dropped] == [(10.4, 11.2)]
    assert ModelCall.objects.filter(purpose="probe_video").count() == seen.refused.probes
    told = (
        "The AI model's safety filter refused some of your page's video 1's pictures "
        "(reason: pictures), so seconds 10.4-11.2 of it are dropped and the rest was watched."
    )
    assert video_notices(api, session_id) == [("problem", told)]
    assert [
        warning["text"] for warning in warnings_for_ad(job) if warning["kind"] == PAGE_VIDEO.name
    ] == [told]
    probes = f"{seen.refused.probes} probes"
    assert probes not in immediate
    assert probes in ask_about_watch(fake_model, say)


def test_a_video_refused_for_its_transcript_is_kept_without_its_words(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    half_minute: bytes,
) -> None:
    serve(httpserver, "/cdn/videos/routine.mp4", half_minute, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    fake_model.respond("transcribe_product_video", {"text": "Words in the refused sound."})

    def watch(request: ModelRequest[Any]) -> dict[str, Any]:
        if request.handoff.model_dump()["transcript"]:
            raise BlockedBySafetyFilter("The video was blocked: PROHIBITED_CONTENT.")
        assert request.handoff.model_dump()["transcript"] == ""
        return watched(moments=[moment(0.0, 12.0, "The cap comes off.")])

    fake_model.answer_unscripted("watch_video", watch)

    read(fake_model, say, shampoo_page_url)

    job = Job.objects.get()
    (video,) = job.product.videos.all()
    assert watcher_calls() == ["watch_video"] * 3
    requests = watcher_requests(fake_model)
    assert [request.handoff.model_dump()["transcript"] for request in requests] == [
        "Words in the refused sound.",
        "Words in the refused sound.",
        "",
    ]
    assert requests[0].images == requests[1].images == requests[2].images
    seen = watch_of(video)
    assert seen is not None
    assert [(m.start, m.end) for m in seen.moments] == [(0.0, 12.0)]
    # The words from the refused sound never reach the planner.
    assert seen.transcript == video.transcript == ""
    assert seen.transcript_words == []
    assert not job.product.videos.exclude(transcript="").exists()
    assert seen.refused is not None
    assert (seen.refused.reason, seen.refused.dropped, seen.refused.probes) == ("sound", [], 0)
    told = (
        "The AI model's safety filter refused words from your page's video 1's transcript. "
        "Its pictures were watched, and the refused words were left out."
    )
    assert video_notices(api, session_id) == [("problem", told)]
    assert [
        warning["text"] for warning in warnings_for_ad(job) if warning["kind"] == PAGE_VIDEO.name
    ] == [told]


def test_a_video_refused_on_every_sheet_is_dropped_as_all_of_it(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    read_then_watch: Callable[[], str],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    serve(
        httpserver, "/cdn/videos/routine.mp4", a_video(32, 32, sound=False, seconds=2), "video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    watch, probe = refusing(lambda start, end: True, lambda start, end: watched())
    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted("probe_video", probe)

    immediate = read_then_watch()
    read(fake_model, say, shampoo_page_url)

    # Two whole watches and four probes for three sheets. Reading the page again does not
    # search a video already thrown out.
    assert watcher_calls() == ["watch_video"] * 2 + ["probe_video"] * 4
    probed = [
        seconds_of(request)
        for request in watcher_requests(fake_model)
        if request.purpose == "probe_video"
    ]
    assert probed == [(0.0, 1.6), (0.0, 0.8), (1.6, 2.0), (0.8, 1.6)]
    job = Job.objects.get()
    (video,) = job.product.videos.all()
    assert video.watched is None
    # The record is kept with the video it threw out.
    assert video.thrown_out == (
        "The AI model's safety filter refused all of it: seconds 0-2 dropped, after 4 probes."
    )
    assert video.transcript == ""
    # No look frame entered the library.
    assert not [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    told = (
        "The AI model's safety filter refused all of your page's video 1 (reason: all), so "
        "seconds 0-2 of it are dropped and the ad is planned without it."
    )
    assert video_notices(api, session_id) == [("problem", told)]
    assert [
        warning["text"] for warning in warnings_for_ad(job) if warning["kind"] == PAGE_VIDEO.name
    ] == [told]
    assert "4 probes" not in immediate
    assert producer_turns() == 4  # Two owner requests, each with a tool call and reply.
    assert "4 probes" in watch_evidence(3)


def test_a_look_frame_is_kept_in_its_safe_part_and_both_refusals_are_told(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    read_then_watch: Callable[[], str],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    serve(httpserver, "/cdn/videos/long.mp4", a_video(32, 32, sound=True, seconds=42), "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/long.mp4"))
    fake_model.respond(
        "transcribe_product_video",
        {
            "text": "Refused words. Retained words.",
            "words": [
                {"text": "Refused words.", "start": 1.0, "end": 1.5},
                {"text": "Retained words.", "start": 41.7, "end": 41.9},
            ],
        },
    )
    watch_pictures, probe = refusing(
        overlapping((40.8, 41.6)),
        lambda start, end: watched(
            look_frames=[look_frame(0.2, "The result.")] if start == 41.6 else [],
        ),
    )

    def watch(request: ModelRequest[Any]) -> dict[str, Any]:
        if "Refused words." in request.handoff.model_dump()["transcript"]:
            raise BlockedBySafetyFilter("The video was blocked: PROHIBITED_CONTENT.")
        return watch_pictures(request)

    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted("probe_video", probe)

    immediate = read_then_watch()

    job = Job.objects.get()
    seen = watch_of(job.product.videos.get())
    assert seen is not None
    assert seen.look_frames == [41.8]
    (frame,) = [item.source for item in library_of(job) if isinstance(item.source, LookFrame)]
    assert frame.second == 41.8
    assert seen.transcript == "Retained words."
    [(level, warning)] = video_notices(api, session_id)
    assert level == "problem"
    assert "40.8-41.6" in warning
    assert "refused words were left out" in warning
    assert "refused words were left out" not in immediate
    evidence = ask_about_watch(fake_model, say)
    assert "40.8-41.6" in evidence
    assert "refused words were left out" in evidence


def test_the_search_stops_at_16_probes_and_drops_the_parts_not_probed(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    minute: bytes,
) -> None:
    serve(httpserver, "/cdn/videos/film.mp4", minute, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/film.mp4"))
    # Only the first sheet and a sheet in the second call pass. The budget is shared.
    passing = [(0.0, 0.8), (50.4, 51.2)]
    watch, probe = refusing(
        lambda start, end: not any(since <= start and end <= to for since, to in passing),
        lambda start, end: watched(moments=[moment(0.2, 0.6, "The cap comes off.")]),
    )
    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted("probe_video", probe)

    read(fake_model, say, shampoo_page_url)

    assert watcher_calls() == ["watch_video"] * 2 + ["probe_video"] * 16 + ["watch_video"] * 3
    job = Job.objects.get()
    (video,) = job.product.videos.all()
    seen = watch_of(video)
    assert seen is not None
    assert [(m.start, m.end) for m in seen.moments] == [(0.2, 0.6)]
    assert seen.refused is not None
    assert (seen.refused.reason, seen.refused.probes) == ("pictures", 16)
    assert [(span.start, span.end) for span in seen.refused.dropped] == [(0.8, 60.0)]
    assert video_notices(api, session_id) == [
        (
            "problem",
            "The AI model's safety filter refused some of your page's video 1's pictures "
            "(reason: pictures), so seconds 0.8-60 of it are dropped and the rest was "
            "watched.",
        )
    ]


def test_both_halves_passing_are_both_watched_and_nothing_is_dropped(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    serve(
        httpserver, "/cdn/videos/routine.mp4", a_video(32, 32, sound=True, seconds=24), "video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    # Refused only whole: each half on its own passes.
    watch, probe = refusing(
        lambda start, end: end - start > 12,
        lambda start, end: watched(
            moments=[moment(0.0, 12.0, f"Step from {start:g} s.")],
            colour="black" if start == 0 else "green",
        ),
    )
    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted("probe_video", probe)

    read(fake_model, say, shampoo_page_url)

    assert watcher_calls().count("watch_video") == 4
    seen = watch_of(Job.objects.get().product.videos.get())
    assert seen is not None
    assert [(m.start, m.end, m.happens) for m in seen.moments] == [
        (0.0, 12.0, "Step from 0 s."),
        (12.0, 24.0, "Step from 12 s."),
    ]
    # As many seconds of each colour: the first seen.
    assert seen.colour == "black"
    assert seen.refused is not None
    assert (seen.refused.reason, seen.refused.dropped) == ("pictures", [])
    assert video_notices(api, session_id) == [
        (
            "problem",
            "The AI model's safety filter refused your page's video 1 whole (reason: pictures), "
            "then let each part of it through, so nothing of it is dropped.",
        )
    ]


def test_a_group_refusal_checks_smaller_groups_within_the_probe_cap(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    routine = a_video(32, 32, sound=False, seconds=8)
    serve(httpserver, "/cdn/videos/routine.mp4", routine, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    watch, probe = refusing(
        lambda start, end: round(end - start, 2) > 2.4,
        lambda start, end: watched(moments=[moment(0, end - start, "A step.")]),
    )
    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted("probe_video", probe)

    read(fake_model, say, shampoo_page_url)

    seen = watch_of(Job.objects.get().product.videos.get())
    assert seen is not None and seen.refused is not None
    assert [(m.start, m.end) for m in seen.moments] == [(0, 2.4), (2.4, 4), (4, 6.4), (6.4, 8)]
    assert seen.refused.dropped == []
    assert watcher_calls().count("probe_video") == seen.refused.probes <= 16


def test_a_refusal_the_second_ask_gets_past_is_still_told_in_red(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    half_minute: bytes,
) -> None:
    serve(httpserver, "/cdn/videos/routine.mp4", half_minute, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    fake_model.respond(
        "watch_video",
        BlockedBySafetyFilter("The video was blocked: OTHER."),
        watched(moments=[moment(0.0, 12.0, "The cap comes off.")]),
    )
    fake_model.respond("transcribe_product_video", {"text": "Open it."})

    read(fake_model, say, shampoo_page_url)

    assert watcher_calls() == ["watch_video"] * 2
    seen = watch_of(Job.objects.get().product.videos.get())
    assert seen is not None
    assert seen.transcript == "Open it."
    assert seen.refused is not None
    assert seen.refused.reason == "asked again"
    assert video_notices(api, session_id) == [
        (
            "problem",
            "The AI model's safety filter refused your page's video 1 once, then let it "
            "through when it was asked again, so nothing of it is dropped.",
        )
    ]


@pytest.mark.parametrize(
    ("failure", "calls", "kept"),
    [
        (OutsideServiceDown("429 Too Many Requests"), 2, True),
        (AnswerTookTooLong("The watcher took over 600 s."), 1, False),
    ],
    ids=["a rate limit, retried", "a timeout, not retried"],
)
def test_a_rate_limit_or_a_timeout_is_never_a_refusal(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    half_minute: bytes,
    failure: Exception,
    calls: int,
    kept: bool,
) -> None:
    serve(httpserver, "/cdn/videos/routine.mp4", half_minute, "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    fake_model.respond("watch_video", failure, watched())

    read(fake_model, say, shampoo_page_url)

    assert watcher_calls() == ["watch_video"] * calls
    (video,) = Job.objects.get().product.videos.all()
    assert (watch_of(video) is not None) == kept
    assert not video.thrown_out
    told = video_notices(api, session_id)
    assert not any("safety filter" in text for _, text in told)
    assert told == (
        []
        if kept
        else [
            (
                "problem",
                "Your page's video 1 couldn't be watched, so the ad is planned without it.",
            )
        ]
    )


def test_a_part_refused_when_watched_is_dropped_and_a_probe_answer_that_cant_be_read_passes(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    serve(
        httpserver, "/cdn/videos/routine.mp4", a_video(32, 32, sound=True, seconds=24), "video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))

    def watch(request: ModelRequest[Any]) -> dict[str, Any]:
        if seconds_of(request) in {(0.0, 24.0), (0.0, 12.0)}:
            raise BlockedBySafetyFilter("The video was blocked: PROHIBITED_CONTENT.")
        return watched(moments=[moment(0.0, 5.0, "It is rinsed off.")])

    # The probe of 0-12 s answers with nothing readable: it wasn't refused.
    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted(
        "probe_video", lambda request: {} if seconds_of(request)[0] == 0 else {"word": "bottle"}
    )

    read(fake_model, say, shampoo_page_url)

    assert watcher_calls().count("watch_video") == 4
    seen = watch_of(Job.objects.get().product.videos.get())
    assert seen is not None
    assert [(m.start, m.end) for m in seen.moments] == [(12.0, 17.0)]
    assert seen.refused is not None
    assert seen.refused.reason == "pictures"
    assert seen.refused.probes > 0
    assert [(span.start, span.end) for span in seen.refused.dropped] == [(0.0, 12.0)]
    assert [text for _, text in video_notices(api, session_id)] == [
        "The AI model's safety filter refused some of your page's video 1's pictures "
        "(reason: pictures), so seconds 0-12 of it are dropped and the rest was watched."
    ]


def test_a_part_that_doesnt_show_this_product_is_left_out_of_what_is_kept(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    serve(
        httpserver, "/cdn/videos/routine.mp4", a_video(32, 32, sound=True, seconds=24), "video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/routine.mp4"))
    watch, probe = refusing(
        lambda start, end: end - start > 12,
        lambda start, end: watched(
            shows_this_product=start > 0,
            moments=[moment(0.0, 12.0, f"Step from {start:g} s.")],
            look_frames=[look_frame(1.0, f"A frame from {start:g} s.")],
            colour="black" if start == 0 else "green",
        ),
    )
    fake_model.respond(
        "transcribe_product_video",
        {
            "text": "Other product. This product.",
            "words": [
                {"text": "Other", "start": 1.0, "end": 1.5},
                {"text": "product.", "start": 1.5, "end": 2.0},
                {"text": "This", "start": 16.0, "end": 16.5},
                {"text": "product.", "start": 16.5, "end": 17.0},
            ],
        },
    )
    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted("probe_video", probe)

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    seen = watch_of(video)
    assert seen is not None
    assert not video.thrown_out
    assert [(m.start, m.end, m.happens) for m in seen.moments] == [(12.0, 24.0, "Step from 12 s.")]
    assert any(12.5 <= second <= 13.5 for second in seen.look_frames)
    assert all(second >= 12 for second in seen.look_frames)
    assert (seen.colour, seen.transcript) == ("green", "This product.")


def test_refused_seconds_cover_the_whole_sheets_the_filter_left_out(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
) -> None:
    serve(httpserver, "/cdn/videos/short.mp4", a_video(32, 32, sound=True, seconds=12), "video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/short.mp4"))
    # An objection from 6-7 s spans two four-frame sheets, which cover 5.6-7.2 s.
    watch, probe = refusing(
        overlapping((6.0, 7.0)),
        lambda start, end: watched(moments=[moment(0.0, 3.0, f"Step from {start:g} s.")]),
    )
    fake_model.answer_unscripted("watch_video", watch)
    fake_model.answer_unscripted("probe_video", probe)

    read(fake_model, say, shampoo_page_url)

    assert any(
        len(request.images) == 1
        for request in watcher_requests(fake_model)
        if request.purpose == "probe_video"
    )
    seen = watch_of(Job.objects.get().product.videos.get())
    assert seen is not None
    assert [(m.start, m.end) for m in seen.moments] == [(0.0, 3.0), (7.2, 10.2)]
    assert seen.refused is not None
    assert [(span.start, span.end) for span in seen.refused.dropped] == [(5.6, 7.2)]
