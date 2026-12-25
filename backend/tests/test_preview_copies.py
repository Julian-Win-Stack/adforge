"""Every finished ad keeps a copy with "AdForge preview" across its picture, beside the clean
file (spec #2083, ticket #2086)."""

import os
import subprocess
import tempfile
import threading
import time
from dataclasses import replace
from io import StringIO
from pathlib import Path

import PIL.Image
import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from kombu.exceptions import OperationalError
from pytest_django import DjangoCaptureOnCommitCallbacks

from adforge import file_store
from chat import session_copy
from chat.models import Session
from jobs import notices, phone_labels, preview_copy, tasks
from jobs.models import Job, ProducedItem, Product
from jobs.notices import warnings_for_ad

from .conftest import shop_owner

pytestmark = [pytest.mark.django_db, pytest.mark.real_preview_mark]


def video(*, size: str = "108x192", seconds: float = 1.0, sound: bool = True) -> bytes:
    """A real grey video as an ad is encoded, of a size quick to encode again."""
    heard = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100"] if sound else []
    with tempfile.TemporaryDirectory() as folder:
        made = f"{folder}/ad.mp4"
        subprocess.run(
            [settings.FFMPEG, "-nostdin", "-loglevel", "error"]
            + ["-f", "lavfi", "-i", f"color=c=0x606060:s={size}:r=25", *heard]
            + ["-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", made],
            check=True,
            capture_output=True,
        )
        return Path(made).read_bytes()


def saved_ad(
    data: bytes | None = None, *, key: str = "", version: int = 1, name: str = "ad.mp4"
) -> ProducedItem:
    """A finished ad of the shop owner's, its file `data` or the one already kept at `key`."""
    session = Session.objects.create(owner=shop_owner())
    product = Product.objects.create(session=session, product_url="https://shop.test/p")
    job = Job.objects.create(session=session, product=product)
    return ProducedItem.objects.create(
        job=job,
        kind=ProducedItem.Kind.FINISHED_AD,
        version=version,
        file=key or file_store.save(name, video() if data is None else data),
    )


def preview_files() -> list[Path]:
    folder = Path(settings.MEDIA_ROOT) / "previews"
    return sorted(folder.iterdir()) if folder.exists() else []


def first_frame(key: str, folder: Path) -> PIL.Image.Image:
    shown = folder / "frame.png"
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-y", "-loglevel", "error"]
        + ["-i", str(file_store.path_of(key)), "-frames:v", "1", str(shown)],
        check=True,
        capture_output=True,
    )
    with PIL.Image.open(shown) as read:
        return read.convert("L")


@pytest.mark.real_ffmpeg
def test_the_copy_is_the_same_video_with_the_mark_over_the_whole_picture(tmp_path: Path) -> None:
    clean = video(size="540x960", seconds=2)
    # A name the copy's random one can't hold by chance.
    ad = saved_ad(clean, name="clean-video.mp4")

    key = preview_copy.made(ad)

    before = phone_labels.probe(file_store.path_of(ad.file))
    after = phone_labels.probe(file_store.path_of(key))
    assert before is not None and after is not None
    assert (after.width, after.height) == (540, 960)
    assert float(after.frame_rate) == 25
    assert after.streams == ("video", "audio")
    assert after.frames == before.frames == "50"
    assert after.seconds == pytest.approx(before.seconds, abs=0.05)
    assert after.level <= phone_labels.PHONE_LEVEL
    # The clean file is as it was, and its name can't be told from the copy's.
    assert file_store.read(ad.file) == clean
    assert Path(ad.file).stem not in key
    # The words reach every part of the picture, see-through: no part can be cropped clean.
    marked = first_frame(key, tmp_path)
    for across in range(2):
        for down in range(4):
            part = marked.crop(
                (across * 270, down * 240, across * 270 + 270, down * 240 + 240)
            ).getextrema()
            assert isinstance(part[1], int | float)
            assert 130 < part[1] < 190, (across, down, part)


def test_asked_again_the_same_copy_is_given() -> None:
    ad = saved_ad()

    first = preview_copy.made(ad)

    assert preview_copy.made(ProducedItem.objects.get(pk=ad.pk)) == first
    assert len(preview_files()) == 1


def test_a_video_shown_again_as_a_new_version_or_in_a_chats_copy_shares_its_copy() -> None:
    ad = saved_ad()
    again = saved_ad(key=ad.file, version=2)

    key = preview_copy.made(ad)

    assert preview_copy.kept(again) == key
    # A version made from the same file after the copy was.
    later = saved_ad(key=ad.file)
    assert preview_copy.made(later) == key
    session = ad.job.session
    assert session is not None
    copied = session_copy.copy(session)
    assert ProducedItem.objects.get(job__session=copied).preview_file == key
    assert len(preview_files()) == 1


def test_a_copy_whose_file_is_gone_is_made_again() -> None:
    ad = saved_ad()
    file_store.delete(preview_copy.made(ad))
    assert preview_copy.kept(ad) is None

    assert file_store.exists(preview_copy.made(ad))


@pytest.mark.django_db(transaction=True)
def test_two_callers_at_once_make_it_once(monkeypatch: pytest.MonkeyPatch) -> None:
    ad = saved_ad()
    drawn: list[Path] = []

    def slow(clean: Path, copy: Path) -> None:
        drawn.append(clean)
        time.sleep(0.5)
        copy.write_bytes(clean.read_bytes())

    monkeypatch.setattr(preview_copy, "_mark", slow)
    keys: list[str] = []

    def ask() -> None:
        try:
            keys.append(preview_copy.made(ProducedItem.objects.get(pk=ad.pk)))
        finally:
            connection.close()

    callers = [threading.Thread(target=ask) for _ in range(2)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()

    assert len(drawn) == 1
    assert len(keys) == 2 and len(set(keys)) == 1


def test_the_copy_is_made_after_the_ad_is_saved(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    ad = saved_ad()

    with django_capture_on_commit_callbacks(execute=True):
        preview_copy.make_later(ad)
        assert preview_copy.kept(ad) is None

    assert preview_copy.kept(ad) is not None


def test_a_video_that_cant_be_marked_leaves_a_notice_and_the_clean_ad() -> None:
    ad = saved_ad(b"not a video")

    preview_copy.make_preview_copy(ad.pk)

    [warning] = warnings_for_ad(Job.objects.get())
    assert warning["kind"] == notices.PREVIEW_COPY_NOT_MADE.name
    assert file_store.read(ad.file) == b"not a video"
    assert preview_copy.kept(ad) is None
    assert preview_files() == []


def test_a_copy_that_isnt_the_same_video_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    ad = saved_ad()
    real = phone_labels.probe

    def shorter(file: Path) -> phone_labels.Probed | None:
        found = real(file)
        assert found is not None
        return replace(found, seconds=found.seconds - 0.5) if file.name == "preview.mp4" else found

    monkeypatch.setattr(phone_labels, "probe", shorter)

    with pytest.raises(preview_copy.NotMade):
        preview_copy.made(ad)
    assert preview_files() == []


def test_a_copy_that_cant_be_saved_whole_leaves_no_file(monkeypatch: pytest.MonkeyPatch) -> None:
    ad = saved_ad()

    def full(_: int) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(preview_copy.NotMade, match="No space left"):
        preview_copy.made(ad)

    assert preview_files() == []


def test_whoever_asks_for_a_missing_copy_is_told_to_ask_again_and_it_is_made_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ad = saved_ad()
    key = preview_copy.settle_key(ad.file)
    assert preview_copy.is_preview(key)
    queued: list[int] = []
    monkeypatch.setattr(preview_copy, "_queue", queued.append)

    # The worker hasn't got to it yet, however many viewers ask.
    assert not preview_copy.ready(key)
    assert not preview_copy.ready(key)
    assert queued == [ad.pk]

    preview_copy.make_preview_copy(ad.pk)

    assert preview_copy.ready(key)
    assert preview_copy.made(ad) == key


def test_a_copy_that_cant_be_made_is_not_tried_for_every_viewer() -> None:
    key = preview_copy.settle_key(saved_ad(b"not a video").file)

    assert not preview_copy.ready(key)
    assert not preview_copy.ready(key)

    # Told to the developer once, however many viewers ask.
    assert len(warnings_for_ad(Job.objects.get())) == 1
    assert not preview_copy.ready("previews/nobody.mp4")


def test_a_queue_that_is_down_leaves_a_notice(
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    ad = saved_ad()

    def down(**_: object) -> None:
        raise OperationalError("no redis")

    monkeypatch.setattr(preview_copy.make_preview_copy, "apply_async", down)
    with django_capture_on_commit_callbacks(execute=True):
        preview_copy.make_later(ad)

    [warning] = warnings_for_ad(Job.objects.get())
    assert warning["kind"] == notices.PREVIEW_COPY_NOT_MADE.name


def test_the_command_makes_each_missing_copy_and_can_run_again() -> None:
    already = saved_ad()
    kept = preview_copy.made(already)
    missing = saved_ad(video(seconds=0.4))
    shown_again = saved_ad(key=missing.file)
    # A version saved while its video's copy was being made.
    blank = saved_ad(key=already.file)
    broken = saved_ad(b"not a video")
    gone = saved_ad(b"gone")
    file_store.delete(gone.file)
    said, failed = StringIO(), StringIO()

    call_command("make_preview_copies", stdout=said, stderr=failed)

    assert "Made 1" in said.getvalue()
    assert broken.file in failed.getvalue()
    assert preview_copy.kept(already) == kept
    assert ProducedItem.objects.get(pk=blank.pk).preview_file == kept
    assert preview_copy.kept(missing) == preview_copy.kept(shown_again) is not None
    assert len(preview_files()) == 2

    said = StringIO()
    call_command("make_preview_copies", stdout=said, stderr=StringIO())
    assert "Made 0" in said.getvalue()
    assert len(preview_files()) == 2


def test_the_nightly_clean_up_keeps_an_old_copy() -> None:
    key = preview_copy.made(saved_ad())
    os.utime(file_store.path_of(key), (0, 0))

    tasks.delete_old_clip_snapshots()
    tasks.delete_old_sent_pictures()

    assert file_store.exists(key)
