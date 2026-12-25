"""An H.264 video says in its header which level of decoder it needs. iPhones refuse to play
one labelled above their decoder's level, 5.2, even when it would decode fine. Ads made
before #1406 were labelled 6.2: their shared links opened on a crossed-out play button on
every iPhone, while laptops played them. Their label is fixed here in place, without
encoding them again, so links already sent start to work."""

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from django.conf import settings

# The highest H.264 level, times ten, an iPhone's decoder takes.
PHONE_LEVEL = 52

_TIMEOUT_SECONDS = 120

# A stream copy keeps every frame; its length may differ by a rounding in the container.
_SECONDS_APART = 0.1


class RelabelFailed(Exception):
    """ffmpeg couldn't relabel a video, or its new label still asks too much of a phone."""


def level_of(video: Path) -> int | None:
    """The H.264 level `video` says it needs, times ten; None for a file with no H.264."""
    found = probe(video)
    return found.level if found is not None else None


def relabel_for_phones(video: Path) -> bool:
    """Fix the label of an MP4 whose H.264 says it needs more than a phone decodes: the timing
    in its header set to its real frame rate, and the level worked out again from that. Only
    the header changes; every frame decodes to the same picture and the sound is copied.
    The file is swapped whole, at the same place, only once the copy holds the same streams,
    frames and length. False, untouched, for any other file."""
    before = probe(video)
    if before is None or before.level <= PHONE_LEVEL:
        return False
    # H.264 counts its time in fields, two to a frame.
    ticks = before.frame_rate * 2
    relabelled = video.with_name(f"{video.name}.relabelled")
    try:
        try:
            ran = subprocess.run(
                [settings.FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
                + ["-i", str(video), "-map", "0", "-c", "copy", "-bsf:v"]
                + [f"h264_metadata=tick_rate={ticks.numerator}/{ticks.denominator}:level=auto"]
                + ["-movflags", "+faststart", "-f", "mp4", str(relabelled)],
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as late:
            raise RelabelFailed(f"ffmpeg took over {late.timeout:g} seconds") from late
        if ran.returncode != 0:
            raise RelabelFailed(ran.stderr.strip()[-2000:])
        after = probe(relabelled)
        if after is None or after.level > PHONE_LEVEL:
            level = after.level if after is not None else None
            raise RelabelFailed(f"its new label is level {level}, still above {PHONE_LEVEL}")
        if (after.streams, after.frames) != (before.streams, before.frames) or abs(
            after.seconds - before.seconds
        ) > _SECONDS_APART:
            raise RelabelFailed(
                f"the copy holds {after.streams} streams, {after.frames} frames and "
                f"{after.seconds:g} s, not {before.streams}, {before.frames} and "
                f"{before.seconds:g} s"
            )
        shutil.copymode(video, relabelled)
        # On disk before it takes the original's place, so a power cut can't leave it empty.
        with relabelled.open("rb") as written:
            os.fsync(written.fileno())
        relabelled.replace(video)
    finally:
        relabelled.unlink(missing_ok=True)
    return True


@dataclass(frozen=True)
class Probed:
    level: int
    width: int
    height: int
    frame_rate: Fraction
    # Each stream's kind, in order, such as ("video", "audio").
    streams: tuple[str, ...]
    frames: str
    seconds: float


def probe(video: Path) -> Probed | None:
    """What ffprobe reads of an MP4 whose first picture is H.264; None for any other file."""
    probed = subprocess.run(
        [settings.FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json"]
        + [str(video)],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
    )
    if probed.returncode != 0:
        return None
    read = json.loads(probed.stdout)
    streams = read.get("streams", [])
    pictures = [stream for stream in streams if stream.get("codec_type") == "video"]
    if not pictures or pictures[0].get("codec_name") != "h264" or "level" not in pictures[0]:
        return None
    picture = pictures[0]
    return Probed(
        level=int(picture["level"]),
        width=int(picture["width"]),
        height=int(picture["height"]),
        frame_rate=Fraction(picture["r_frame_rate"]),
        streams=tuple(stream.get("codec_type", "") for stream in streams),
        frames=str(picture.get("nb_frames", "")),
        seconds=float(read.get("format", {}).get("duration", 0)),
    )
