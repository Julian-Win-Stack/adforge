"""Measure the cuts in a reference ad from its video frames.

A slow cross-fade can be missed. A sudden flash or very fast motion can split a shot.
"""

import json
import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

from adforge.media import VIDEO_FILE_ONLY

SCENE_CHANGE_THRESHOLD = 10
SHORTEST_SHOT_SECONDS = 0.3
TIMESTAMP_PRECISION = 1_000_000  # FFmpeg's AVTB time base is in microseconds.
_TIMEOUT_SECONDS = 120
_CUT_PTS = re.compile(r"^frame:\s*\d+\s+pts:\s*(-?\d+)")


class VideoUnreadable(Exception):
    """The attached file could not be read as a video."""


@dataclass(frozen=True)
class Shot:
    start: float
    end: float


@dataclass(frozen=True)
class ShotMeasurement:
    duration: float
    shots: tuple[Shot, ...]


def measure_shots(file: Path) -> ShotMeasurement:
    """The video's length and contiguous shots, measured in seconds from its start."""
    try:
        duration = _duration(file)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("no positive duration")
        decoded = _read(
            [settings.FFMPEG, "-nostdin", "-loglevel", "error", "-xerror", *VIDEO_FILE_ONLY]
            + ["-i", str(file), "-map", "0:V:0", "-vf"]
            + [
                f"settb=AVTB,scdet=threshold={SCENE_CHANGE_THRESHOLD},"
                "metadata=mode=print:key=lavfi.scd.time:file=-",
                "-fps_mode",
                "passthrough",
                "-abort_on",
                "empty_output",
                "-f",
                "null",
                "-",
            ]
        ).splitlines()
        # The metadata filter prints an integer PTS next to each detected cut. Older
        # FFmpeg builds round the neighbouring lavfi.scd.time value to six significant
        # digits, which can move the cut after the only frame of a shot.
        times = [
            int(cut[1]) / TIMESTAMP_PRECISION for line in decoded if (cut := _CUT_PTS.match(line))
        ]
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise VideoUnreadable("Couldn't read the attached file as a video.") from error
    cuts = sorted({time for time in times if 0 < time < duration})
    shots: list[Shot] = []
    start = 0.0
    for end in [*cuts, duration]:
        length = end - start
        if length < SHORTEST_SHOT_SECONDS and not math.isclose(length, SHORTEST_SHOT_SECONDS):
            if not shots:
                # The opening is short. Leave its start in place for the next shot.
                continue
            shots[-1] = Shot(shots[-1].start, end)
        else:
            shots.append(Shot(start, end))
        start = end
    return ShotMeasurement(duration, tuple(shots) or (Shot(0.0, duration),))


def _duration(file: Path) -> float:
    """Use the container's duration, or measure to the end of its last packet."""
    probe = [settings.FFPROBE, "-v", "error", *VIDEO_FILE_ONLY, "-of", "json", "-show_entries"]
    reported = json.loads(_read([*probe, "format=duration", str(file)]))["format"].get("duration")
    if reported and reported != "N/A":
        return float(reported)
    # Streaming WebM can omit the duration. Include each packet's playback
    # time as well as when it starts, including any audio after the last video frame.
    probed = json.loads(
        _read([*probe, "packet=pts_time,duration_time:format=start_time", str(file)])
    )
    end = max(
        (
            float(packet["pts_time"]) + float(packet.get("duration_time", 0))
            for packet in probed.get("packets", [])
            if "pts_time" in packet
        ),
        default=0,
    )
    return end - float(probed.get("format", {}).get("start_time", 0))


def _read(command: list[str]) -> str:
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        check=True,
    ).stdout
