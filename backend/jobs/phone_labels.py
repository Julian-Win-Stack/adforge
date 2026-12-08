"""An H.264 video says in its header which level of decoder it needs. iPhones refuse to play
one labelled above their decoder's level, 5.2, even when it would decode fine. Ads made
before #1406 were labelled 6.2: their shared links opened on a crossed-out play button on
every iPhone, while laptops played them. Their label is fixed here in place, without
encoding them again, so links already sent start to work."""

import json
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

from django.conf import settings

# The highest H.264 level, times ten, an iPhone's decoder takes.
PHONE_LEVEL = 52

_TIMEOUT_SECONDS = 120


class RelabelFailed(Exception):
    """ffmpeg couldn't relabel a video, or its new label still asks too much of a phone."""


def level_of(video: Path) -> int | None:
    """The H.264 level `video` says it needs, times ten; None for a file with no H.264."""
    stream = _picture(video)
    return int(stream["level"]) if stream is not None else None


def relabel_for_phones(video: Path) -> bool:
    """Fix the label of an MP4 whose H.264 says it needs more than a phone decodes: the timing
    in its header set to its real frame rate, and the level worked out again from that. Only
    the header changes; every frame decodes to the same picture and the sound is copied.
    The file is swapped whole, at the same place. False, untouched, for any other file."""
    stream = _picture(video)
    if stream is None or int(stream["level"]) <= PHONE_LEVEL:
        return False
    # H.264 counts its time in fields, two to a frame.
    ticks = Fraction(stream["r_frame_rate"]) * 2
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
        level = level_of(relabelled)
        if level is None or level > PHONE_LEVEL:
            raise RelabelFailed(f"its new label is level {level}, still above {PHONE_LEVEL}")
        shutil.copymode(video, relabelled)
        relabelled.replace(video)
    finally:
        relabelled.unlink(missing_ok=True)
    return True


def _picture(video: Path) -> dict[str, str] | None:
    probed = subprocess.run(
        [settings.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_streams"]
        + ["-of", "json", str(video)],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
    )
    if probed.returncode != 0:
        return None
    streams = json.loads(probed.stdout).get("streams", [])
    if not streams or streams[0].get("codec_name") != "h264" or "level" not in streams[0]:
        return None
    stream: dict[str, str] = streams[0]
    return stream
