"""Store a video the shop owner sent as a smaller copy (spec #1612).

The chat takes videos of any size up to a safety stop, so a short clip from a good phone can
be hundreds of MB. Once it is saved, the stored file is replaced, under the same key, by an
H.264 copy with AAC sound, scaled down (never up) only as far as it still covers the ad's
frame. Its length, its sound and its chat number stay the same. A video already small enough,
or too long to be watched, is left as it is. If the copy can't be made (or the video is a
WebM, which can't hold H.264), the original stays and a developer notice is recorded; the
owner is told nothing."""

import json
import logging
import math
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

from adforge import file_store
from adforge.media import VIDEO_FILE_ONLY, playback_audio_stream
from chat.models import Message, Session
from jobs import notices
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.product_videos import file_duration

logger = logging.getLogger(__name__)

# The containers that hold H.264 and AAC, by the stored file's extension. A WebM can't, so it
# is left as it was sent.
_CONTAINERS = {".mp4": "mp4", ".mov": "mov"}
# The owner's footage must not look compressed (Julian, Dec 11 2026): CRF 18 is close to what
# the eye can't tell from the source (lower is closer), and a preset no faster than medium
# keeps detail at that size. Only the picture's size is cut, never its look.
_QUALITY = 18
_PRESET = "medium"
# The worker runs many steps at once, each with ffmpeg or ffprobe calls that time out: one
# owner video mustn't take every core.
_THREADS = 2
# A 3-minute 4K video takes a few minutes on the app's machine; this only stops a stuck run.
_TIMEOUT_SECONDS = 30 * 60
_PROBE_TIMEOUT_SECONDS = 120
# The shrunk copy's length may differ from the original's by a frame or two of rounding.
_LENGTH_SLACK_SECONDS = 0.25


@dataclass(frozen=True)
class _Picture:
    """The video's picture as it plays: its width and height once turned upright."""

    width: int
    height: int


def shrink(session: Session, key: str) -> None:
    """Replace the stored video at `key` with a smaller copy, if it needs one."""
    path = file_store.path_of(key)
    picture = _picture(path)
    if picture is None:
        # Not a video ffprobe can read: the watcher says so if the video is ever used.
        return
    length = file_duration(path)
    if length is not None and length > settings.WATCH_VIDEO_MOST_SECONDS:
        # Too long to be watched, which the watcher tells the owner: not worth minutes of
        # encoding.
        return
    size = _shrunk_size(picture)
    if size is None:
        return
    container = _CONTAINERS.get(path.suffix.lower())
    if container is None:
        _not_shrunk(session, key, "a WebM can't hold H.264, and its key stays the same")
        return
    copy = path.with_name(f".shrinking-{path.name}")
    try:
        _encode(path, copy, size, container)
        _check(path, copy, size)
    except (subprocess.SubprocessError, OSError, _NotTheSame) as failed:
        copy.unlink(missing_ok=True)
        _not_shrunk(session, key, _short(failed))
        return
    if copy.stat().st_size >= path.stat().st_size:
        # Already smaller than any copy: the original is kept.
        copy.unlink()
        return
    # Renamed over the original in one step: a reader that has it open keeps reading it.
    os.replace(copy, path)


def _not_shrunk(session: Session, key: str, why: str) -> None:
    logger.warning("couldn't shrink the owner video %s: %s", key, why)
    notices.record(
        session,
        notices.OWNER_VIDEO_NOT_SHRUNK,
        f"The video {key} couldn't be made smaller, so it is kept as it was sent: {why}",
        Message.Level.PROBLEM,
    )


def _picture(path: Path) -> _Picture | None:
    """The first video track's upright size; None if ffprobe can't read it."""
    try:
        probed = subprocess.run(
            [settings.FFPROBE, "-v", "error", *VIDEO_FILE_ONLY, "-select_streams", "v:0"]
            + ["-show_entries", "stream=width,height:stream_tags=rotate"]
            + ["-show_entries", "stream_side_data=rotation", "-of", "json", str(path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
        )
        streams = json.loads(probed.stdout or "{}").get("streams") or []
    except subprocess.TimeoutExpired, json.JSONDecodeError:
        return None
    if probed.returncode != 0 or not streams:
        return None
    stream = streams[0]
    width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
    if width <= 0 or height <= 0:
        return None
    if _turned(stream) % 180 == 90:
        width, height = height, width
    return _Picture(width, height)


def _turned(stream: dict[str, object]) -> int:
    """How many degrees a phone said to turn the picture when playing it."""
    for side_data in stream.get("side_data_list") or []:  # type: ignore[attr-defined]
        if "rotation" in side_data:
            return round(float(side_data["rotation"]))
    tags = stream.get("tags") or {}
    return round(float(tags.get("rotate", 0)))  # type: ignore[attr-defined]


def _shrunk_size(picture: _Picture) -> tuple[int, int] | None:
    """The upright size that still covers the ad's frame, scaled down only: None when the
    video is no bigger than that already."""
    scale = max(FRAME_WIDTH / picture.width, FRAME_HEIGHT / picture.height)
    if scale >= 1:
        return None
    return _even(picture.width, scale), _even(picture.height, scale)


def _even(length: int, scale: float) -> int:
    """`length` scaled, rounded up to an even number (H.264's colour needs one), never past
    the original."""
    return min(math.ceil(length * scale / 2) * 2, length - length % 2)


def _encode(path: Path, copy: Path, size: tuple[int, int], container: str) -> None:
    sound = playback_audio_stream(path, timeout=_PROBE_TIMEOUT_SECONDS)
    with_sound = ["-an"] if sound is None else ["-map", f"0:{sound}", "-c:a", "aac", "-b:a", "192k"]
    subprocess.run(
        [settings.FFMPEG, "-nostdin", "-y", "-loglevel", "error", *VIDEO_FILE_ONLY]
        + ["-i", str(path), "-map", "0:v:0", "-vf", f"scale={size[0]}:{size[1]}"]
        + ["-c:v", "libx264", "-preset", _PRESET, "-crf", str(_QUALITY), "-pix_fmt", "yuv420p"]
        + ["-threads", str(_THREADS)]
        + [*with_sound, "-movflags", "+faststart", "-f", container, str(copy)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_TIMEOUT_SECONDS,
        check=True,
    )


class _NotTheSame(Exception):
    """The copy isn't the same video at the new size."""


def _check(path: Path, copy: Path, size: tuple[int, int]) -> None:
    """Make sure the copy has the new size and the original's length."""
    made = _picture(copy)
    if made is None or (made.width, made.height) != size:
        raise _NotTheSame(f"the copy isn't a {size[0]}x{size[1]} video")
    before, after = file_duration(path), file_duration(copy)
    if before is None or after is None or abs(before - after) > _LENGTH_SLACK_SECONDS:
        raise _NotTheSame(f"the copy lasts {after} s, the original {before} s")


def _short(failed: BaseException) -> str:
    said = failed.stderr if isinstance(failed, subprocess.CalledProcessError) else None
    detail = said.decode(errors="replace").strip() if isinstance(said, bytes) else str(failed)
    return detail[-500:] or type(failed).__name__
