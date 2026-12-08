"""Ads made before #1406 say they need H.264 level 6.2, which iPhones refuse to play: their
shared links opened on a crossed-out play button. `label_videos_for_phones` fixes the label
of each such ad in place, without encoding it again, so links already sent start to work."""

import hashlib
import json
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest
from django.conf import settings
from django.core.management import call_command
from django.http import FileResponse
from django.test import Client

from adforge import file_store
from chat import messages
from chat.models import Attachment, Message, Session

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db


def video(*, level: str) -> bytes:
    """A short video with sound whose H.264 says it needs `level`, as x264 writes it when told."""
    folder = Path(settings.MEDIA_ROOT)
    folder.mkdir(parents=True, exist_ok=True)
    made = folder / f"made-{level}.mp4"
    subprocess.run(
        [settings.FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
        + ["-f", "lavfi", "-i", "color=c=red:s=72x128:r=25"]
        + ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=8000", "-t", "1"]
        + ["-c:v", "libx264", "-level", level, "-pix_fmt", "yuv420p", "-c:a", "aac"]
        + [str(made)],
        check=True,
        capture_output=True,
        timeout=60,
    )
    data = made.read_bytes()
    made.unlink()
    return data


class Probed(NamedTuple):
    level: int
    streams: int
    frames: str


def probed(data: bytes) -> Probed:
    """The H.264 level a video says it needs, how many streams it has, and an MD5 of every
    decoded frame."""
    with_file = Path(settings.MEDIA_ROOT) / "probed.mp4"
    with_file.write_bytes(data)
    try:
        streams = subprocess.run(
            [settings.FFPROBE, "-v", "error", "-show_streams", "-of", "json", str(with_file)],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        frames = subprocess.run(
            [settings.FFMPEG, "-v", "error", "-i", str(with_file), "-map", "0:v", "-f", "md5", "-"],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        with_file.unlink()
    found = json.loads(streams.stdout)["streams"]
    (picture,) = [stream for stream in found if stream["codec_type"] == "video"]
    return Probed(int(picture["level"]), len(found), frames.stdout.strip())


def finished_ad(chat: Session, data: bytes, *, role: str = "agent") -> Attachment:
    message = messages.add(
        chat,
        role=Message.Role(role),
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, file_store.save("ad.mp4", data))],
    )
    attachment: Attachment = message.attachments.get()
    return attachment


def test_an_ad_labelled_beyond_a_phone_is_relabelled_in_place_and_its_link_plays_it() -> None:
    owner = signed_in_client()
    chat = Session.objects.get(pk=owner.post("/api/sessions/", {}, format="json").json()["id"])
    too_high = video(level="6.2")
    fine = video(level="3.0")
    old_ad = finished_ad(chat, too_high)
    new_ad = finished_ad(chat, fine)
    owners_own = finished_ad(chat, too_high, role="user")
    message = Message.objects.get(attachments=old_ad)
    link = owner.post(
        f"/api/sessions/{chat.pk}/messages/{message.seq}/attachments/1/share/"
    ).json()["link"]
    token = link.rsplit("/watch/", 1)[1]

    call_command("label_videos_for_phones")

    relabelled = file_store.read(old_ad.file)
    before, after = probed(too_high), probed(relabelled)
    assert before.level == 62
    # Labelled for what it is, a tiny video at 25 frames a second; nothing else changed:
    # the sound is still there and every frame decodes to the same picture.
    assert after.level <= 52
    assert after.streams == before.streams == 2
    assert after.frames == before.frames
    # The link already sent now gives the relabelled file, at the same place.
    got = Client().get(f"/shared/{token}/video.mp4")
    assert isinstance(got, FileResponse)
    assert b"".join(got.streaming_content) == relabelled
    # A video a phone already plays is left exactly as it was, and so is the owner's own file.
    assert hashlib.sha256(file_store.read(new_ad.file)).digest() == hashlib.sha256(fine).digest()
    assert file_store.read(owners_own.file) == too_high
