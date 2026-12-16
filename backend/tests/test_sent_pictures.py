"""On Bedrock every picture of a chat goes inside every Claude request. Each picture's sent
copy is made once and kept beside the media, so any worker process reads it instead of
shrinking and converting the picture again before every turn (Dec 16 2026: 14 s a turn)."""

import base64
import io
import os
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import PIL.Image
import PIL.ImageOps
import pytest
from celery.schedules import crontab
from pytest_django import Settings

from adforge import file_store
from gateway import anthropic_adapter, gateway
from gateway.fake import FakeModel
from gateway.types import Image, LoadedImage
from jobs import tasks

_DAY = 24 * 60 * 60


def _stored_picture(
    name: str,
    *,
    format: str = "PNG",
    size: tuple[int, int] = (300, 200),
    colour: tuple[int, int, int] = (200, 40, 10),
) -> Image:
    file = io.BytesIO()
    PIL.Image.new("RGB", size, colour).save(file, format=format)
    return Image(label="Photo 1", key=file_store.save(name, file.getvalue()))


def _as_sent_before(image: Image) -> bytes:
    """What the request carried before sent copies were kept, made here without the code
    under test: the picture shrunk to fit 2048 px and saved again in its own format, then a
    JPEG as it is, anything else as JPEG at quality 90 on white."""
    with PIL.Image.open(io.BytesIO(file_store.read(image.key))) as opened:
        file_format = opened.format
        opened.thumbnail((2048, 2048))
        shrunk = io.BytesIO()
        PIL.ImageOps.exif_transpose(opened).save(shrunk, format=file_format)
    if file_format == "JPEG":
        return shrunk.getvalue()
    with PIL.Image.open(shrunk) as again:
        picture = again.convert("RGBA")
    flat = PIL.Image.new("RGB", picture.size, (255, 255, 255))
    flat.paste(picture, mask=picture.getchannel("A"))
    out = io.BytesIO()
    flat.save(out, format="JPEG", quality=90)
    return out.getvalue()


def _a_new_worker_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing kept in this process's memory, as in another of the 128 worker processes."""
    monkeypatch.setattr(gateway, "_shrunk_lately", OrderedDict())
    monkeypatch.setattr(gateway, "_inline_sizes", OrderedDict())
    monkeypatch.setattr(anthropic_adapter, "_inlined_lately", OrderedDict())


@pytest.fixture
def on_bedrock(settings: Settings) -> None:
    settings.CLAUDE_BEDROCK_API_KEY = "bedrock-key"


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many times a picture is opened to be shrunk or converted."""
    count: list[int] = []
    open_picture = PIL.Image.open

    def counted(*args: Any, **kwargs: Any) -> PIL.Image.Image:
        count.append(1)
        return open_picture(*args, **kwargs)

    monkeypatch.setattr(PIL.Image, "open", counted)
    return count


@pytest.mark.parametrize("format", ["PNG", "JPEG"])
def test_the_sent_copy_holds_the_same_bytes_the_request_carried_before(
    on_bedrock: None, format: str
) -> None:
    image = _stored_picture(f"drawing.{format.lower()}", format=format, size=(2304, 4096))

    sent = gateway.load_for_claude(image)

    assert (sent.label, sent.key, sent.media_type) == ("Photo 1", image.key, "image/jpeg")
    assert sent.data == _as_sent_before(image)
    # Sent as it is: a JPEG isn't converted again on its way into the request.
    assert base64.b64decode(anthropic_adapter._as_jpeg(sent)) == sent.data


def test_another_worker_process_reads_the_sent_copy_and_converts_nothing(
    on_bedrock: None, monkeypatch: pytest.MonkeyPatch, opened: list[int]
) -> None:
    image = _stored_picture("drawing.png", size=(1152, 2048))
    first = gateway.load_for_claude(image)
    _a_new_worker_process(monkeypatch)
    opened.clear()

    again = gateway.load_for_claude(Image(label="Scene 2 picture", key=image.key))

    assert opened == []
    assert (again.label, again.data) == ("Scene 2 picture", first.data)
    assert gateway.inline_size(image) == len(anthropic_adapter._as_jpeg(first))
    assert opened == []


def test_a_sent_copy_deleted_by_the_clean_up_is_made_again_with_the_same_bytes(
    on_bedrock: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = _stored_picture("drawing.png")
    first = gateway.load_for_claude(image)
    for copy in Path(file_store.path_of("")).glob("sent-*.jpg"):
        copy.unlink()
    _a_new_worker_process(monkeypatch)

    assert gateway.load_for_claude(image).data == first.data


def test_each_stored_picture_gets_its_own_sent_copy(on_bedrock: None) -> None:
    red = _stored_picture("drawing.png")
    file = io.BytesIO()
    PIL.Image.new("RGB", (300, 200), (10, 40, 200)).save(file, format="PNG")
    blue = Image(label="Photo 2", key=file_store.save("drawing.png", file.getvalue()))

    assert gateway.load_for_claude(red).data != gateway.load_for_claude(blue).data
    assert len(list(Path(file_store.path_of("")).glob("sent-*.jpg"))) == 2


def test_a_sent_copy_is_kept_only_on_bedrock(opened: list[int]) -> None:
    image = _stored_picture("drawing.png")

    loaded = gateway.load_for_claude(image)

    # Claude's own API takes uploads of the shrunk picture as it is.
    assert loaded == gateway._load(image)
    assert list(Path(file_store.path_of("")).glob("sent-*.jpg")) == []


def test_on_bedrock_a_drawing_gets_its_sent_copy_the_moment_it_is_drawn(
    db: None, on_bedrock: None, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = gateway.draw_picture(job=None, purpose="draw_person", prompt="A potter.")
    _a_new_worker_process(monkeypatch)
    converted: list[int] = []
    monkeypatch.setattr(anthropic_adapter, "jpeg_sent", lambda image: converted.append(1))

    gateway.load_for_claude(Image(label="Person 1", key=key))

    assert converted == []


def test_a_drawing_whose_sent_copy_fails_is_still_handed_back_and_copied_later(
    db: None, on_bedrock: None, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = anthropic_adapter.jpeg_sent
    disk_full = [True]

    def broken(image: LoadedImage) -> bytes:
        if disk_full[0]:
            raise OSError("disk full")
        return real(image)

    monkeypatch.setattr(anthropic_adapter, "jpeg_sent", broken)
    key = gateway.draw_picture(job=None, purpose="draw_person", prompt="A potter.")
    disk_full[0] = False
    drawing = Image(label="Person 1", key=key)

    assert gateway.load_for_claude(drawing).data == _as_sent_before(drawing)


def test_a_key_freed_and_taken_by_a_new_picture_gets_the_new_pictures_copy(
    on_bedrock: None,
) -> None:
    old = _stored_picture("clip_frame.png")
    gateway.load_for_claude(old)
    file_store.delete(old.key)
    file = io.BytesIO()
    PIL.Image.new("RGB", (300, 200), (10, 40, 200)).save(file, format="PNG")
    new = Image(label="Photo 1", key=file_store.save("clip_frame.png", file.getvalue()))
    assert new.key == old.key

    assert gateway.load_for_claude(new).data == _as_sent_before(new)


def _aged(path: Path, *, days_old: float) -> Path:
    stamp = time.time() - days_old * _DAY
    os.utime(path, (stamp, stamp))
    return path


def test_the_nightly_clean_up_deletes_only_sent_copies_unused_for_7_days(on_bedrock: None) -> None:
    old = _stored_picture("drawing.png")
    used = _stored_picture("drawing.png", colour=(10, 40, 200))
    gateway.load_for_claude(old)
    gateway.load_for_claude(used)
    copies = sorted(Path(file_store.path_of("")).glob("sent-*.jpg"))
    for copy in copies:
        _aged(copy, days_old=8)
    others = [_aged(file_store.path_of(image.key), days_old=30) for image in (old, used)]
    # Read again: a copy's age counts from its last use.
    gateway.load_for_claude(used)

    count, _ = tasks.delete_old_sent_pictures()

    assert count == 1
    assert len(list(Path(file_store.path_of("")).glob("sent-*.jpg"))) == 1
    assert [path.exists() for path in others] == [True, True]
    assert tasks.delete_old_sent_pictures() == (0, 0)


def test_the_sent_copies_clean_up_runs_once_a_night(settings: Settings) -> None:
    [entry] = [
        each
        for each in settings.CELERY_BEAT_SCHEDULE.values()
        if each["task"] == "jobs.tasks.delete_old_sent_pictures"
    ]
    assert isinstance(entry["schedule"], crontab)
    schedule: Any = entry["schedule"]
    assert (schedule.hour, schedule.minute) == ({11}, {27})  # 3:27 AM Pacific
