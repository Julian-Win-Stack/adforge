"""Big chat videos (spec #1612): limited by length, not size, and stored as a smaller copy."""

import json
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from adforge import file_store
from chat.models import Attachment
from gateway.fake import FakeModel, turn
from jobs import notices
from jobs.models import Job

from .conftest import NOTHING_WATCHED, recorded
from .sent_lists import piece
from .test_one_agent_scene_pictures import saved_plan as saved_plan

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def checked_product(saved_plan: None) -> None:
    job = Job.objects.get()
    job.product.page_html_key = file_store.save("product.html", b"<h1>Stoneware mug</h1>")
    job.product.page_text = "A stoneware mug with a handle."
    job.product.save(update_fields=["page_html_key", "page_text"])


def wide_video(
    width: int, height: int, seconds: float = 1.0, *, turned: int = 0, as_name: str = "wide.mp4"
) -> bytes:
    """A real video with sound, `width` x `height` as stored, `seconds` long, that a phone
    says to play turned by `turned` degrees."""
    codec = ["-c:v", "libvpx-vp9", "-c:a", "libopus"] if as_name.endswith(".webm") else []
    with tempfile.TemporaryDirectory() as folder:
        made = f"{folder}/{as_name}"
        subprocess.run(
            [
                settings.FFMPEG,
                "-nostdin",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc=s={width}x{height}:r=2",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=44100",
                "-t",
                str(seconds),
                *(codec or ["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"]),
                "-pix_fmt",
                "yuv420p",
                made,
            ],
            check=True,
            capture_output=True,
        )
        if turned:
            # As a phone saves it: the picture as filmed, and how far to turn it when played.
            upright = f"{folder}/turned-{as_name}"
            subprocess.run(
                [settings.FFMPEG, "-nostdin", "-loglevel", "error", "-display_rotation"]
                + [str(turned), "-i", made, "-c", "copy", upright],
                check=True,
                capture_output=True,
            )
            made = upright
        return Path(made).read_bytes()


def probed(key: str) -> dict[str, object]:
    """The stored video's first picture size and codec, its length and whether it has sound."""
    shown = subprocess.run(
        [settings.FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json"]
        + [str(file_store.path_of(key))],
        check=True,
        capture_output=True,
        text=True,
    )
    read = json.loads(shown.stdout)
    video = next(s for s in read["streams"] if s["codec_type"] == "video")
    return {
        "width": video["width"],
        "height": video["height"],
        "codec": video["codec_name"],
        "seconds": float(read["format"]["duration"]),
        "sound": any(s["codec_type"] == "audio" for s in read["streams"]),
    }


def send_video(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    name: str,
    content: bytes,
    content_type: str = "video/mp4",
) -> Attachment:
    fake_model.respond("produce", turn(says="Thanks."))
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"text": "Here is my video.", "videos": [SimpleUploadedFile(name, content, content_type)]},
        format="multipart",
    )
    assert sent.status_code == 201, sent.json()
    return Attachment.objects.get(message__role="user", kind=Attachment.Kind.VIDEO)


def test_a_video_over_100_mb_is_accepted_and_saved(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    # A real short clip, padded past the old 100 MB limit: ffprobe still reads it.
    big = piece(2.0) + b"\0" * 101_000_000

    attachment = send_video(fake_model, api, session_id, "big.mp4", big)

    assert file_store.path_of(attachment.file).stat().st_size == len(big)


def test_a_video_over_the_safety_stop_is_refused(
    api: APIClient, session_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chat import api as chat_api

    monkeypatch.setattr(chat_api, "MOST_VIDEO_BYTES", 3)
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"videos": [SimpleUploadedFile("huge.mov", b"1234", "video/quicktime")]},
        format="multipart",
    )

    assert sent.status_code == 400
    assert "huge.mov is over" in str(sent.json())
    assert not Attachment.objects.filter(message__role="user").exists()


def test_the_chat_tells_the_page_the_video_limits(api: APIClient, session_id: str) -> None:
    shown = api.get(f"/api/sessions/{session_id}/").json()

    assert shown["video_limits"] == {
        "most_seconds": settings.WATCH_VIDEO_MOST_SECONDS,
        "most_bytes": 2_000_000_000,
    }


def test_a_video_over_the_length_limit_is_accepted_then_reported_too_long(
    fake_model: FakeModel,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    settings: object,
) -> None:
    settings.WATCH_VIDEO_MOST_SECONDS = 2  # type: ignore[attr-defined]
    fake_model.respond("watch_video", NOTHING_WATCHED)
    fake_model.respond(
        "produce",
        turn(calls=[("add_to_library", {"photos": [], "videos": [1]})]),
        turn(says="Thanks."),
    )

    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"text": "My video.", "videos": [SimpleUploadedFile("long.mp4", piece(3.0), "video/mp4")]},
        format="multipart",
    )

    assert sent.status_code == 201, sent.json()
    assert any(
        "is 3 s long, over the 2 s the app watches, so it wasn't watched" in text
        for _, text in recorded(api, session_id)
    )


@pytest.mark.real_ffmpeg
def test_a_4k_wide_video_is_stored_smaller_and_still_covers_the_ad_frame(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    attachment = send_video(fake_model, api, session_id, "wide.mp4", wide_video(3840, 2160))

    stored = probed(attachment.file)
    assert (stored["width"], stored["height"]) == (3414, 1920)
    assert stored["codec"] == "h264"
    assert stored["sound"] is True
    assert stored["seconds"] == pytest.approx(1.0, abs=0.1)
    assert recorded(api, session_id, kind=notices.OWNER_VIDEO_NOT_SHRUNK.name) == []


def test_a_small_video_is_left_untouched(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    small = piece(2.0)

    attachment = send_video(fake_model, api, session_id, "small.mp4", small)

    assert file_store.read(attachment.file) == small


def test_a_failed_shrink_keeps_the_original_and_records_a_notice(
    fake_model: FakeModel, api: APIClient, session_id: str, settings: object
) -> None:
    wide = wide_video(2160, 3840)
    settings.FFMPEG = "/bin/false"  # type: ignore[attr-defined]

    attachment = send_video(fake_model, api, session_id, "tall.mp4", wide)

    assert file_store.read(attachment.file) == wide
    [(level, text)] = recorded(api, session_id, kind=notices.OWNER_VIDEO_NOT_SHRUNK.name)
    assert level == "problem"
    assert "couldn't be made smaller" in text


def test_the_smaller_copy_is_saved_at_near_source_quality(
    fake_model: FakeModel, api: APIClient, session_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    wide = wide_video(2160, 3840)
    ran: list[list[str]] = []
    run = subprocess.run

    def watched(arguments: list[str], **given: object) -> object:
        ran.append([str(each) for each in arguments])
        return run(arguments, **given)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", watched)

    send_video(fake_model, api, session_id, "tall.mp4", wide)

    [encode] = [each for each in ran if "libx264" in each]
    assert int(encode[encode.index("-crf") + 1]) <= 18
    slow_enough = {"medium", "slow", "slower", "veryslow", "placebo"}
    assert encode[encode.index("-preset") + 1] in slow_enough


@pytest.mark.real_ffmpeg
def test_a_phone_video_turned_upright_is_shrunk_by_its_upright_size(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    # Stored wide, played tall: upright it is 2160 x 3840, so half size covers the frame.
    attachment = send_video(
        fake_model, api, session_id, "phone.mp4", wide_video(3840, 2160, turned=90)
    )

    stored = probed(attachment.file)
    assert (stored["width"], stored["height"]) == (1080, 1920)


def test_a_big_webm_is_kept_as_sent_and_says_why(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    webm = wide_video(2160, 3840, as_name="tall.webm")

    attachment = send_video(fake_model, api, session_id, "tall.webm", webm, "video/webm")

    assert file_store.read(attachment.file) == webm
    [(_, text)] = recorded(api, session_id, kind=notices.OWNER_VIDEO_NOT_SHRUNK.name)
    assert "WebM can't hold H.264" in text


def test_a_video_too_long_to_watch_is_not_shrunk(
    fake_model: FakeModel, api: APIClient, session_id: str, settings: object
) -> None:
    settings.WATCH_VIDEO_MOST_SECONDS = 1  # type: ignore[attr-defined]
    wide = wide_video(2160, 3840, seconds=2.0)

    attachment = send_video(fake_model, api, session_id, "long.mp4", wide)

    assert file_store.read(attachment.file) == wide
    assert recorded(api, session_id, kind=notices.OWNER_VIDEO_NOT_SHRUNK.name) == []
