"""Break down an owner video through chat with the paid services faked."""

import io
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import PIL.Image
import pytest
from django.conf import settings
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Attachment
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs.library import library_of
from jobs.models import Job, ReferenceAdBreakdown

from .conftest import handoffs, paid_for, recorded, results_of
from .test_owner_video_purpose import send_video
from .test_reference_shots import video

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.real_ffmpeg]

TOOL = "break_down_reference_ad"
LABEL = "label_reference_ad"
TRANSCRIBE = "transcribe_reference_ad"


@pytest.fixture
def two_shots(tmp_path: Path) -> Path:
    return video(tmp_path / "silent.mp4", ("black", 1.0), ("white", 1.0))


@pytest.fixture
def speaking_ad(two_shots: Path) -> bytes:
    with_sound = two_shots.with_name("speaking.mp4")
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-loglevel", "error", "-i", str(two_shots)]
        + ["-f", "lavfi", "-i", "sine=frequency=500", "-c:v", "copy", "-shortest", str(with_sound)],
        capture_output=True,
        check=True,
        timeout=30,
    )
    return with_sound.read_bytes()


def breakdown_turn(fake_model: FakeModel, number: int = 1) -> None:
    fake_model.respond(
        "produce", turn(calls=[(TOOL, {"video": number})]), turn(says="Here are my ideas.")
    )


def answer() -> dict[str, Any]:
    return {
        "hook": "Question",
        "pace": "Quick cuts",
        "shots": [
            {
                "number": 1,
                "kind": "Person talking to camera",
                "shows": "The presenter in front of a dark background",
                "camera": "Static",
                "on_screen": "Try this",
                "speaker": "on screen",
            },
            {
                "number": 2,
                "kind": "Product alone",
                "shows": "A box on a bright tabletop",
                "camera": "Push in",
                "on_screen": "",
                "speaker": "voice-over",
            },
        ],
    }


def test_owner_video_is_measured_labelled_and_reused_in_the_same_chat(
    fake_model: FakeModel,
    page_read: str,
    api: APIClient,
    session_id: str,
    say: Callable[..., None],
    speaking_ad: bytes,
) -> None:
    job = Job.objects.get()
    page_text = job.product.page_text
    library = library_of(job)
    words = [
        {"text": "First", "start": 0.2, "end": 0.5},
        {"text": "Second", "start": 1.1, "end": 1.4},
    ]
    fake_model.respond(TRANSCRIBE, {"text": "First Second", "words": words})
    fake_model.respond(LABEL, answer())
    breakdown_turn(fake_model)

    send_video(api, session_id, "Make an ad like the one I attached.", speaking_ad)

    assert len(handoffs(LABEL)) == 1
    (labelled,) = ModelCall.objects.filter(purpose=LABEL)
    assert labelled.session_id == job.session_id
    assert len(labelled.images) == 2
    assert all("Frames at" in image["label"] for image in labelled.images)
    for image, brightness in zip(labelled.images, (0, 255), strict=True):
        with PIL.Image.open(io.BytesIO(file_store.read(image["key"]))) as sheet:
            assert sheet.convert("L").getextrema() == (brightness, brightness)
    assert labelled.handoff["shots"] == [
        {"number": 1, "start": 0.0, "end": 1.0, "words": [words[0]]},
        {"number": 2, "start": 1.0, "end": labelled.handoff["duration"], "words": [words[1]]},
    ]
    assert page_text not in str(labelled.handoff)
    (text,) = results_of(TOOL)
    assert "2 shots" in text and "Question" in text and "Quick cuts" in text
    lines = text.splitlines()
    assert "0–1 s" in lines[1] and "Try this" in lines[1] and "First" in lines[1]
    assert "Product alone" in lines[2] and "Push in" in lines[2] and "Second" in lines[2]
    assert "skeleton" in lines[-1]
    assert all(
        "Try this" not in message["text"]
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
    )

    stored = ReferenceAdBreakdown.objects.get(session_id=session_id)
    assert stored.file == Attachment.objects.get(kind=Attachment.Kind.VIDEO).file
    assert stored.shots[0]["words"] == [words[0]]
    assert stored.shots[0]["on_screen"] == "Try this"
    job.product.refresh_from_db()
    assert job.product.page_text == page_text
    assert library_of(job) == library
    assert not job.product.videos.exists()

    breakdown_turn(fake_model)
    say("Look at that same reference ad again.")

    assert results_of(TOOL) == [text, text]
    assert paid_for().count(LABEL) == paid_for().count(TRANSCRIBE) == 1
    assert ReferenceAdBreakdown.objects.filter(session_id=session_id).count() == 1


def test_the_label_call_is_asked_again_when_it_reorders_the_measured_shots(
    fake_model: FakeModel,
    page_read: str,
    api: APIClient,
    session_id: str,
    two_shots: Path,
) -> None:
    labels = answer()
    fake_model.respond(LABEL, {**labels, "shots": labels["shots"][::-1]}, labels)
    breakdown_turn(fake_model)

    send_video(api, session_id, "Make an ad like this.", two_shots.read_bytes())

    assert paid_for().count(LABEL) == 2
    assert TRANSCRIBE not in paid_for()
    assert "2 shots" in results_of(TOOL)[0]
    stored = ReferenceAdBreakdown.objects.get(session_id=session_id)
    assert [shot["number"] for shot in stored.shots] == [1, 2]
    assert [shot["words"] for shot in stored.shots] == [[], []]


def test_an_over_limit_reference_ad_is_refused_before_paid_calls(
    fake_model: FakeModel,
    page_read: str,
    api: APIClient,
    session_id: str,
    two_shots: Path,
    settings: Settings,
) -> None:
    settings.WATCH_VIDEO_MOST_SECONDS = 1
    breakdown_turn(fake_model)

    send_video(api, session_id, "Make an ad like this.", two_shots.read_bytes())

    assert results_of(TOOL) == ["Refused: the video is 2 s long, over the 1 s limit."]
    assert LABEL not in paid_for() and TRANSCRIBE not in paid_for()
    assert not ReferenceAdBreakdown.objects.exists()


def test_the_reference_tool_needs_a_product_page(
    fake_model: FakeModel, api: APIClient, session_id: str, two_shots: Path
) -> None:
    breakdown_turn(fake_model)

    send_video(api, session_id, "Make an ad like this.", two_shots.read_bytes())

    assert "the product page hasn't been read yet" in results_of(TOOL)[0]
    assert LABEL not in paid_for() and TRANSCRIBE not in paid_for()


def test_the_reference_tool_needs_an_owner_video_number_from_this_chat(
    fake_model: FakeModel, page_read: str, api: APIClient, session_id: str, two_shots: Path
) -> None:
    breakdown_turn(fake_model, number=2)

    send_video(api, session_id, "Make an ad like this.", two_shots.read_bytes())

    assert results_of(TOOL) == ["Refused: the chat has no owner video 2."]
    assert LABEL not in paid_for() and TRANSCRIBE not in paid_for()


def test_a_reference_ad_with_failed_transcription_is_labelled_without_speech(
    fake_model: FakeModel,
    page_read: str,
    api: APIClient,
    session_id: str,
    speaking_ad: bytes,
) -> None:
    fake_model.respond(TRANSCRIBE, OutsideServiceDown("audio service unavailable"))
    fake_model.respond(LABEL, answer())
    breakdown_turn(fake_model)

    send_video(api, session_id, "Make an ad like this.", speaking_ad)

    assert all(not shot["words"] for shot in handoffs(LABEL)[0]["shots"])
    assert "Said: none" in results_of(TOOL)[0]
    assert ReferenceAdBreakdown.objects.filter(session_id=session_id).exists()
    assert (
        "problem",
        "The reference ad couldn't be transcribed (audio service unavailable). "
        "The breakdown uses frames alone.",
    ) in recorded(api, session_id)


def test_a_blocked_reference_ad_tells_the_owner_and_keeps_no_breakdown(
    fake_model: FakeModel,
    page_read: str,
    api: APIClient,
    session_id: str,
    sentry_events: list[dict[str, Any]],
    two_shots: Path,
) -> None:
    fake_model.respond(LABEL, BlockedBySafetyFilter("Video frames refused"))
    breakdown_turn(fake_model)

    send_video(api, session_id, "Make an ad like this.", two_shots.read_bytes())

    text = (
        "I couldn't watch the video you sent, so I can't copy it. "
        "I'm carrying on with my own ideas."
    )
    assert text in [
        message["text"]
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        if message["role"] == "notice"
    ]
    assert ("problem", text) in recorded(api, session_id)
    assert ["notice", "reference_ad_failed"] in [
        event.get("fingerprint") for event in sentry_events
    ]
    assert (
        "the owner was told the video couldn't be watched. Use your own ideas."
        in results_of(TOOL)[0]
    )
    assert paid_for().count(LABEL) == 1
    assert not ReferenceAdBreakdown.objects.exists()
