"""Find audible beats and fit scene lengths to them (#773, #1136)."""

import itertools
import math
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import librosa
import numpy as np
from scipy.signal import find_peaks  # type: ignore[import-untyped]

from adforge import file_store

from . import music_ending
from .assembly import seconds_of
from .models import ProducedItem
from .music_audio import ANALYSIS_SAMPLE_RATE, MusicTiming, read_music

HOP = 256  # About 12 ms per onset frame.
MIN_ONSET_PROMINENCE_DB = 1.0
SHORTEST_TRACK_SECONDS = 2.0
# Music is read this far past what the ad needs.
READ_PAST_SECONDS = 2.0
MIN_BEATS = 3
MIN_TEMPO_CORRELATION = 0.10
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


def track_beats(samples: np.ndarray) -> list[float] | None:
    """The beat times in mono `samples` at ANALYSIS_SAMPLE_RATE, from their first sample."""
    if len(samples) < SHORTEST_TRACK_SECONDS * ANALYSIS_SAMPLE_RATE:
        return None
    onset = librosa.onset.onset_strength(
        y=samples, sr=ANALYSIS_SAMPLE_RATE, hop_length=HOP, n_fft=512
    )
    peaks, _ = find_peaks(onset, prominence=MIN_ONSET_PROMINENCE_DB, distance=2)
    if len(peaks) < MIN_BEATS:
        return None
    # Spectral onsets detect changes a volume envelope misses. Compress their strengths
    # so a regular quieter pulse can carry more weight than a few loud accents.
    envelope = np.sqrt(onset)
    _, frames = librosa.beat.beat_track(
        onset_envelope=envelope, sr=ANALYSIS_SAMPLE_RATE, hop_length=HOP, trim=False
    )
    if len(frames) < MIN_BEATS:
        return None
    # Even noise can supply peaks near a guessed beat. Check that the onset envelope
    # actually repeats at the fitted tempo, allowing a couple of frames of variation.
    lag = round(float(np.median(np.diff(frames))))
    correlation = librosa.autocorrelate(envelope - envelope.mean(), max_size=lag + 3)
    if correlation[max(1, lag - 2) :].max() < MIN_TEMPO_CORRELATION * correlation[0]:
        return None
    # The tracker can extrapolate through silence and between hits. Use the nearest
    # audible onset within one cut's tolerance and place it at the start of its rise.
    nearest = librosa.util.match_events(frames, peaks)
    matched = [
        int(peaks[index])
        for frame, index in zip(frames, nearest, strict=True)
        if abs(frame - peaks[index]) * HOP / ANALYSIS_SAMPLE_RATE <= 0.08
    ]
    if len(matched) < MIN_BEATS or len(matched) < 2 / 3 * len(frames):
        return None
    starts = librosa.onset.onset_backtrack(np.asarray(matched), onset)
    return sorted({float(frame) * HOP / ANALYSIS_SAMPLE_RATE for frame in starts})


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
            # Beyond `through` only the track's length is needed, which ffprobe reads.
            read = None if through is None else through + READ_PAST_SECONDS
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


def music_join(
    music: ProducedItem, ad: music_ending.Placement
) -> music_ending.MusicJoin | music_ending.NoEnding | None:
    """How the ad's music ends on its song's own final hit, or why it can't; None for a
    track shorter than the ad, which plays as it always has. The song's ending is found once
    and saved with the music; after that only the opening and the ending are read."""
    rate = ANALYSIS_SAMPLE_RATE
    with tempfile.TemporaryDirectory() as folder:
        track = Path(folder) / "music"
        track.write_bytes(file_store.read(music.file))
        try:
            ending = music_ending.ending_of(music.music_ending)
            if ending is None:
                pcm, timing = read_music(track)
                samples = np.frombuffer(pcm, dtype="<f4")
                if timing.seconds < ad.ad_seconds:
                    return None
                ending = music_ending.find_ending(samples, rate)
                music.music_ending = ending.record()
                music.save(update_fields=["music_ending"])
            else:
                if isinstance(ending, music_ending.NoEnding):
                    return ending
                pcm, timing = read_music(track, seconds=ad.ad_seconds + READ_PAST_SECONDS)
                if timing.start + timing.seconds < ad.ad_seconds:
                    return None
                samples = np.zeros(round(ending.last_sound * rate) + rate, dtype="<f4")
                opening = np.frombuffer(pcm, dtype="<f4")[: len(samples)]
                samples[: len(opening)] = opening
                start = max(0.0, ending.hit - music_ending.ENDING_BEATS_BEFORE_HIT - 1)
                pcm, _ = read_music(track, start=start, seconds=ending.last_sound - start + 0.5)
                first = round(start * rate)
                tail = np.frombuffer(pcm, dtype="<f4")[: len(samples) - first]
                samples[first : first + len(tail)] = tail
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as failed:
            return music_ending.NoEnding(_unreadable(failed))
    if isinstance(ending, music_ending.NoEnding):
        return ending
    found = music_ending.beats_near(track_beats, samples, rate, ending)
    return music_ending.choose_join(samples, rate, timing.start, ending, found, ad)
