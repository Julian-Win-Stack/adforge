"""Measure the ad's audio and choose the gains applied at the join."""

import json
import math
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from django.conf import settings

TARGET_LUFS = -14
LOUDNESS_TOLERANCE_LU = 1
FINAL_PEAK_DBTP = -1
# Leave half a dB for the AAC encode, whose decoded peaks can overshoot.
AAC_HEADROOM_DB = 0.5
ENCODING_PEAK_DBTP = FINAL_PEAK_DBTP - AAC_HEADROOM_DB
MAX_VOICE_GAIN_DB = 12
_NORMALIZE = f"loudnorm=I={TARGET_LUFS}:TP={ENCODING_PEAK_DBTP}:LRA=11"


class MeasurementFailed(Exception):
    """FFmpeg could not measure this audio."""


@dataclass(frozen=True)
class Loudness:
    integrated: float
    true_peak: float
    loudness_range: float
    threshold: float
    offset: float

    @property
    def audible(self) -> bool:
        return math.isfinite(self.integrated)

    @property
    def silent(self) -> bool:
        return self.true_peak == -math.inf

    def normalization(self) -> str:
        """Apply the measured gain, with limiting if the gain would exceed the peak."""
        return (
            f"{_NORMALIZE}:measured_I={self.integrated}:measured_TP={self.true_peak}:"
            f"measured_LRA={self.loudness_range}:measured_thresh={self.threshold}:"
            f"offset={self.offset}:linear=true,aresample=48000"
        )


def measure(media: Path, *, audio_filter: str = "") -> Loudness:
    """Measure only the selected audio stream. An optional filter first selects a cut."""
    loudnorm = f"{_NORMALIZE}:print_format=json"
    filters = f"{audio_filter},{loudnorm}" if audio_filter else loudnorm
    try:
        result = subprocess.run(
            [
                settings.FFMPEG,
                "-hide_banner",
                "-nostats",
                "-nostdin",
                "-i",
                str(media),
                "-vn",
                "-sn",
                "-map",
                "0:a:0",
                "-af",
                filters,
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired as late:
        raise MeasurementFailed(f"ffmpeg took over {late.timeout:g} seconds") from late
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        raise MeasurementFailed(lines[-1] if lines else "ffmpeg failed")

    report = re.search(r'\{\s*"input_i".*?\}', result.stderr, re.S)
    if report is None:
        raise MeasurementFailed("ffmpeg returned no loudness measurement")
    try:
        values = json.loads(report.group())
        measured = Loudness(
            float(values["input_i"]),
            float(values["input_tp"]),
            float(values["input_lra"]),
            float(values["input_thresh"]),
            float(values["target_offset"]),
        )
    except (ValueError, KeyError, TypeError) as invalid:
        raise MeasurementFailed("ffmpeg returned an unreadable loudness measurement") from invalid
    if measured.integrated == -math.inf and (measured.silent or math.isfinite(measured.true_peak)):
        return measured
    if not all(
        math.isfinite(value)
        for value in (
            measured.integrated,
            measured.true_peak,
            measured.loudness_range,
            measured.threshold,
            measured.offset,
        )
    ):
        raise MeasurementFailed("ffmpeg returned an incomplete loudness measurement")
    return measured


def matching_voice_gains(levels: Sequence[float | None]) -> list[float]:
    """Meet at the median measured level, with a cap on raising quiet cuts."""
    measured = [level for level in levels if level is not None]
    if not measured:
        return [0.0] * len(levels)
    target = median(measured)
    return [
        min(target - level, MAX_VOICE_GAIN_DB) if level is not None else 0.0 for level in levels
    ]


def peak_limited_gain(gain_db: float, peak_dbtp: float) -> str:
    """Apply a loudness correction with a limiter on the oversampled waveform."""
    limit = 10 ** (peak_dbtp / 20)
    return (
        f"aresample=192000,volume={gain_db:.3f}dB,"
        f"alimiter=limit={limit:.9f}:level=0:latency=1,aresample=48000"
    )
