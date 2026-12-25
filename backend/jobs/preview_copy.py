"""The preview copy of a finished ad (spec #2083, rule 6): the same video with see-through
"AdForge preview" words repeated across the whole picture, kept beside the clean file for
people who may watch the ad but not have it.

The copy belongs to the video file, not to one version of the ad: a version shown again and a
chat's copy name the same clean file, so they share its preview copy. Its own name says nothing
about the clean file's.

A copy's address is settled before the copy is made (`key_for`), so a page can be given it at
once: whoever then asks for the file waits for it (`wait_for`), and never gets the clean one."""

import functools
import logging
import math
import subprocess
import tempfile
import time
import uuid
from functools import partial
from pathlib import Path

import PIL.Image
import PIL.ImageDraw
import PIL.ImageFilter
import PIL.ImageFont
from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from kombu.exceptions import OperationalError

from adforge import file_store
from adforge.media import VIDEO_FILE_ONLY, failure_detail
from chat.models import Message

from . import assembly, notices, phone_labels
from .job_locks import PREVIEW_COPY_LOCK, one_at_a_time
from .models import ProducedItem

logger = logging.getLogger(__name__)

WORDS = "AdForge preview"
_FONT = "Inter SemiBold"
# The look Julian picked (Dec 24 2026). Lengths are shares of the frame's height, so the mark
# looks the same at any size.
_TEXT_HEIGHT = 0.03
_ROWS_APART = 0.156
# From one start of the words to the next along a row, in widths of the words.
_WORDS_APART = 1.5
_DEGREES = 28
_WHITE = 0.37
_SHADOW = 0.3

# The worker runs many steps at once: a preview copy mustn't take every core.
_THREADS = 2
_TIMEOUT_SECONDS = 600
# The sound is copied and every picture kept, so only the container's rounding may differ.
_SECONDS_APART = 0.1


class NotMade(Exception):
    """The preview copy couldn't be made: why, for a developer."""


# The folder of the file store the copies are in. A chat moved from another machine keeps its
# copies in a folder of this name inside its own.
_FOLDER = "previews/"

# How long a viewer waits for a copy being made: one takes about 12 seconds once a worker is free.
_WAIT_SECONDS = 120.0
_LOOK_EVERY_SECONDS = 0.5
# While a copy is being asked for, or has just failed, viewers don't ask again this soon.
_ASKED_FOR_SECONDS = 60
_FAILED_FOR_SECONDS = 600


def key_for(file: str) -> str:
    """The key the preview copy of the finished ad video `file` has, or will have once made:
    the same for every version whose video is this file."""
    versions = ProducedItem.objects.filter(kind=ProducedItem.Kind.FINISHED_AD, file=file)
    named = versions.exclude(preview_file="").order_by("pk").values_list("preview_file", flat=True)
    key = named.first() or f"{_FOLDER}{uuid.uuid4()}.mp4"
    # Two callers at once: the second finds no blank row left, and both read the first's key.
    versions.filter(preview_file="").update(preview_file=key)
    return named.first() or key


def is_clean_ad(key: str) -> bool:
    """Whether a file-store key is a finished ad's clean video."""
    return ProducedItem.objects.filter(kind=ProducedItem.Kind.FINISHED_AD, file=key).exists()


def is_preview(key: str) -> bool:
    """Whether a file-store key is a preview copy's, made or not."""
    return f"/{_FOLDER}" in f"/{key}"


def wait_for(key: str) -> bool:
    """Whether the preview copy at `key` is there to send, once it is: a missing one is asked
    for and waited for. False when it can't be made, or not soon enough."""
    if file_store.exists(key):
        return True
    ad = ProducedItem.objects.filter(kind=ProducedItem.Kind.FINISHED_AD, preview_file=key).first()
    if ad is None:
        return False
    failed = _failed(key)
    if cache.get(failed) is None and cache.add(f"preview-asked:{key}", True, _ASKED_FOR_SECONDS):
        _queue(ad.pk)
    until = time.monotonic() + _WAIT_SECONDS
    while not file_store.exists(key):
        if cache.get(failed) is not None or time.monotonic() > until:
            return False
        time.sleep(_LOOK_EVERY_SECONDS)
    return True


def _failed(key: str) -> str:
    return f"preview-failed:{key}"


def kept(ad: ProducedItem) -> str | None:
    """The file-store key of the finished ad's preview copy, or None while it has none."""
    key = key_for(ad.file)
    return key if file_store.exists(key) else None


def made(ad: ProducedItem) -> str:
    """The key of the finished ad's preview copy, made now when it is missing. Callers asking
    for the same video at once wait for the one that makes it. Raises NotMade."""
    with one_at_a_time(PREVIEW_COPY_LOCK, ad.file):
        key = key_for(ad.file)
        if file_store.exists(key):
            return key
        try:
            with tempfile.TemporaryDirectory() as folder:
                clean, copy = Path(folder) / "ad.mp4", Path(folder) / "preview.mp4"
                file_store.copy_to(ad.file, clean)
                _mark(clean, copy)
                # Whole or not at all: viewers wait for the file to be there.
                file_store.keep_as(key, copy.read_bytes())
        except (OSError, subprocess.SubprocessError) as failed:
            raise NotMade(failure_detail(failed)) from failed
        return key


def make_later(ad: ProducedItem) -> None:
    """Make the finished ad's preview copy in the background once the ad is saved for good."""
    transaction.on_commit(partial(_queue, ad.pk), robust=True)


def _queue(ad_id: int) -> None:
    try:
        make_preview_copy.apply_async(args=(ad_id,), retry=False)
    except (OperationalError, OSError) as error:
        _tell(ProducedItem.objects.get(pk=ad_id), f"making it was not queued ({error})")


@shared_task
def make_preview_copy(ad_id: int) -> None:
    ad = ProducedItem.objects.select_related("job").filter(pk=ad_id).first()
    if ad is None:
        return
    try:
        made(ad)
    except NotMade as failed:
        cache.set(_failed(key_for(ad.file)), True, _FAILED_FOR_SECONDS)
        _tell(ad, str(failed))


def _tell(ad: ProducedItem, why: str) -> None:
    logger.warning("no preview copy of %s: %s", ad.file, why)
    notices.post_notice(
        ad.job,
        notices.PREVIEW_COPY_NOT_MADE,
        f"The finished ad v{ad.version} ({ad.file}) has no preview copy: {why}. The ad "
        "itself is untouched, and the copy is made when it is next needed.",
        Message.Level.PROBLEM,
    )


def _mark(clean: Path, copy: Path) -> None:
    """Write `clean` with the mark over its picture to `copy`, its sound as it was."""
    before = phone_labels.probe(clean)
    if before is None:
        raise NotMade("its file isn't an H.264 video")
    mark = copy.with_name("mark.png")
    _drawn(before.width, before.height).save(mark)
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-y", "-loglevel", "error"]
        + [*VIDEO_FILE_ONLY, "-i", str(clean), "-i", str(mark)]
        + ["-filter_complex", "[0:v:0][1:v]overlay=0:0[marked]"]
        + ["-map", "[marked]", "-map", "0:a?", "-c:a", "copy", *assembly.VIDEO_ENCODING]
        + ["-threads", str(_THREADS), "-movflags", "+faststart", "-f", "mp4", str(copy)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_TIMEOUT_SECONDS,
        check=True,
    )
    after = phone_labels.probe(copy)
    if after is None:
        raise NotMade("ffmpeg's copy isn't an H.264 video")
    if (
        (after.width, after.height) != (before.width, before.height)
        or abs(after.seconds - before.seconds) > _SECONDS_APART
        or after.level > phone_labels.PHONE_LEVEL
    ):
        raise NotMade(
            f"ffmpeg's copy is {after.width}x{after.height}, {after.seconds:g} s, level "
            f"{after.level}; the ad is {before.width}x{before.height}, {before.seconds:g} s"
        )


@functools.lru_cache(maxsize=4)
def _drawn(width: int, height: int) -> PIL.Image.Image:
    """The mark alone, on a see-through picture of this size: rows of the words climbing to
    the right, each row shifted half a step from the one above."""
    size = max(8, round(height * _TEXT_HEIGHT))
    font = PIL.ImageFont.truetype(assembly.FONTS / assembly.FONT_FILES[_FONT], size)
    # Drawn level on a square the frame fits in at any angle, then turned and cut out.
    side = math.ceil(math.hypot(width, height)) + 2 * size
    level = PIL.Image.new("L", (side, side))
    draw = PIL.ImageDraw.Draw(level)
    step = font.getlength(WORDS) * _WORDS_APART
    for row in range(math.ceil(side / (height * _ROWS_APART))):
        across = -step / 2 * (row % 2)
        while across < side:
            draw.text((across, row * height * _ROWS_APART), WORDS, fill=255, font=font)
            across += step
    left, top = (side - width) // 2, (side - height) // 2
    words = level.rotate(_DEGREES, PIL.Image.Resampling.BICUBIC).crop(
        (left, top, left + width, top + height)
    )
    offset = max(1, round(size * 0.06))
    shadow = PIL.Image.new("L", words.size)
    shadow.paste(words, (offset, offset))
    shadow = shadow.filter(PIL.ImageFilter.GaussianBlur(offset))
    mark = PIL.Image.new("RGBA", words.size, (0, 0, 0, 0))
    mark.putalpha(shadow.point(lambda shade: round(shade * _SHADOW)))
    white = PIL.Image.new("RGBA", words.size, (255, 255, 255, 0))
    white.putalpha(words.point(lambda shade: round(shade * _WHITE)))
    return PIL.Image.alpha_composite(mark, white)
