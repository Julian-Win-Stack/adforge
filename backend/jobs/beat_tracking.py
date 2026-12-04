"""Finding the beats in music samples, with no database or files (#773, #1136), and
compiling it ahead of use.

librosa compiles its beat tracking with numba and caches the compiled code beside its own
files. Processes that compile it at the same time can write a broken cache, and every later
use then crashes the process. warm_up() compiles everything once, before any worker starts:
when the backend image is built, and before tests run in parallel."""

import librosa
import numpy as np
from scipy.signal import find_peaks  # type: ignore[import-untyped]

from . import music_ending
from .music_audio import ANALYSIS_SAMPLE_RATE

HOP = 256  # About 12 ms per onset frame.
MIN_ONSET_PROMINENCE_DB = 1.0
SHORTEST_TRACK_SECONDS = 2.0
MIN_BEATS = 3
MIN_TEMPO_CORRELATION = 0.10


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


def warm_up() -> None:
    """Run the beat tracker and the music ending finder once on a made-up song, so librosa
    compiles and caches everything they use."""
    rate = ANALYSIS_SAMPLE_RATE
    times = np.arange(30 * rate) / rate
    song = 0.25 * np.sin(2 * np.pi * 110 * times)
    for beat in range(60):
        start = round(beat * 0.5 * rate)
        song[start : start + 600] = 0.9 * np.linspace(1, 0, 600)
    ring = np.arange(4 * rate)
    hit = 0.8 * np.exp(-6.0 * ring / len(ring)) * np.sin(2 * np.pi * 660 * ring / rate)
    samples = np.concatenate([song, hit, np.zeros(rate)]).astype(np.float32)
    ending = music_ending.find_ending(samples, rate)
    assert isinstance(ending, music_ending.Ending), ending
    opening = track_beats(samples[: 15 * rate])
    music_ending.choose_join(
        samples,
        rate,
        0.0,
        ending,
        music_ending.beats_near(track_beats, samples, rate, ending),
        music_ending.Placement(10.0, 13.0, opening, [4.0, 7.0], []),
    )
    music_ending.choose_join(
        samples, rate, 0.0, ending, None, music_ending.Placement(10.0, 13.0, None, [], [])
    )


if __name__ == "__main__":
    warm_up()
