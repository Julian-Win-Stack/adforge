"""The clock shared by music analysis and playback."""

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

ANALYSIS_SAMPLE_RATE = 22050
# Only skip a sustained lead-in below the audible range. A quiet intro can start much
# below the rest of the track, so the threshold does not depend on the track's peak level.
_SILENCE = "silencedetect=noise=-70dB:d=0.02"


@dataclass(frozen=True)
class MusicTiming:
    start: float
    seconds: float


def read_music(
    track: Path, *, start: float = 0.0, seconds: float | None = None
) -> tuple[bytes, MusicTiming]:
    """Decode mono float PCM for analysis, measuring silence before the stereo downmix: the
    whole track, or only `seconds` of it from `start`. The timing is of what was read."""
    window = ["-ss", f"{start:.3f}"] if start > 0 else []
    length = ["-t", f"{seconds:.3f}"] if seconds is not None else []
    decoded = subprocess.run(
        [
            settings.FFMPEG,
            "-hide_banner",
            "-nostats",
            *window,
            "-i",
            str(track),
            *length,
            "-map",
            "0:a:0",
            "-af",
            f"asetpts=N/SR/TB,{_SILENCE}",
            "-ac",
            "1",
            "-ar",
            str(ANALYSIS_SAMPLE_RATE),
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        check=True,
        timeout=120,
    )
    duration = len(decoded.stdout) // 4 / ANALYSIS_SAMPLE_RATE
    report = decoded.stderr.decode(errors="replace")
    silence = re.search(r"silence_start: ([\d.]+).*?silence_end: ([\d.]+)", report, re.DOTALL)
    start = 0.0
    if silence and float(silence[1]) == 0:
        end = float(silence[2])
        if end < duration - 1 / ANALYSIS_SAMPLE_RATE:
            start = end
    return decoded.stdout, MusicTiming(start, duration - start)
