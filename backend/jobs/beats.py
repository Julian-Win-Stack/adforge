"""Find audible beats and fit scene lengths to them (#773, #1136)."""

import itertools
import math
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from adforge import file_store

from .assembly import seconds_of
from .beat_tracking import SHORTEST_TRACK_SECONDS, track_beats
from .models import ProducedItem
from .music_audio import ANALYSIS_SAMPLE_RATE, MusicTiming, read_music

# A scene lasts at least one beat: this share of the music's usual gap between beats, so a
# beat a little early still counts.
ONE_BEAT_SHARE = 0.9


def find_beats(music: bytes) -> list[float] | None:
    """The beat times in `music`, an audio file, on its original clock."""
    pcm, timing = _decode(music)
    beats = _track_beats(pcm, timing)
    return [round(timing.start + beat, 3) for beat in beats] if beats is not None else None


def _decode(music: bytes) -> tuple[bytes, MusicTiming]:
    with tempfile.TemporaryDirectory() as folder:
        track = Path(folder) / "music"
        track.write_bytes(music)
        return read_music(track)


def _track_beats(
    pcm: bytes, timing: MusicTiming, *, through: float | None = None
) -> list[float] | None:
    if timing.seconds < SHORTEST_TRACK_SECONDS:
        return None
    first = round(timing.start * ANALYSIS_SAMPLE_RATE)
    last = None if through is None else first + round(through * ANALYSIS_SAMPLE_RATE)
    return track_beats(np.frombuffer(pcm, dtype="<f4")[first:last])


def on_the_beat(
    planned: Sequence[float],
    held: Sequence[float],
    beats: Sequence[float],
    playable_from: Sequence[float] = (),
    *,
    fixed: Sequence[bool] = (),
    allows_cut: Callable[[int, float, float], bool] | None = None,
) -> tuple[list[float], list[int]]:
    """Each scene's length so its cut lands on a beat, and the scenes (by position, from 0)
    whose cut couldn't. A cut goes on the beat nearest its planned place, at least a beat
    after the cut before and within what its clip holds; a clip shorter than planned moves
    every later planned place earlier by what it lacks, so the scenes after it keep their
    lengths and the ad is that much shorter. A scene with no such beat (past the music's last
    beat) keeps its planned length, or its clip's if shorter. A clip can need longer than
    a beat to reach the first frame of its selected window. A fixed text stretch keeps
    its planned length without looking for a beat. An optional check can rule out a cut
    on the ad clock before the nearest beat is chosen.
    """
    gaps = sorted(later - earlier for earlier, later in itertools.pairwise(beats))
    shortest = ONE_BEAT_SHARE * gaps[len(gaps) // 2] if gaps else 0.0
    lengths = []
    off_beat = []
    start = 0.0
    planned_cut = 0.0
    for position, (want, most) in enumerate(zip(planned, held, strict=True)):
        planned_cut += min(want, most)
        if fixed and fixed[position]:
            length = want
        else:
            minimum = max(shortest, playable_from[position]) if playable_from else shortest
            fits = [
                beat
                for beat in beats
                if start + minimum <= beat <= start + most
                and (allows_cut is None or allows_cut(position, start, beat))
            ]
            if fits:
                length = min(fits, key=lambda beat: abs(beat - planned_cut)) - start
            else:
                length = min(want, most)
                off_beat.append(position)
        lengths.append(round(length, 3))
        start = round(start + length, 3)
    return lengths, off_beat


@dataclass(frozen=True)
class Beats:
    """The beats found in the ad's music, or None and why not."""

    times: list[float] | None
    missing: str = ""
    timing: MusicTiming | None = None


def music_beats(
    music: ProducedItem, *, through: float | None = None, repeat: bool = False
) -> Beats:
    """Beat positions on the playback clock, read only as far as `through`, if given, and,
    when the ad may `repeat` the track, including repeats of a shorter track through it."""
    with tempfile.TemporaryDirectory() as folder:
        track = Path(folder) / "music"
        track.write_bytes(file_store.read(music.file))
        try:
            # Decode two seconds past the beat-fitting horizon to check the track's length.
            # ffprobe reads the full length if the decoded span did not reach the end.
            read = None if through is None else through + 2.0
            pcm, timing = read_music(track, seconds=read)
            if read is not None and timing.start + timing.seconds >= read - 0.01:
                timing = MusicTiming(timing.start, seconds_of(track) - timing.start)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as failed:
            return Beats(None, _unreadable(failed))
    times = _track_beats(pcm, timing, through=through)
    if times is None:
        return Beats(None, "no clear beat was found in the music", timing)
    cycles = math.ceil(through / timing.seconds) if through is not None and repeat else 1
    return Beats(
        sorted(
            {round(beat + cycle * timing.seconds, 3) for cycle in range(cycles) for beat in times}
        ),
        timing=timing,
    )


def _unreadable(failed: subprocess.CalledProcessError | subprocess.TimeoutExpired) -> str:
    said = failed.stderr.decode(errors="replace").strip() if failed.stderr else ""
    return f"ffmpeg couldn't read the music ({said or failed})"
