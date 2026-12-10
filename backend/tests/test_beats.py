"""Finding a track's beats (#773) and its length, from the music decoded by ffmpeg."""

import array
import io
import itertools
import math
import statistics
import wave

import numpy as np
import pytest

from adforge import file_store
from gateway.fake import _tone_frames, _with_knocks
from jobs.beats import find_beats, music_length
from jobs.models import ProducedItem

RATE = 8000


def track(seconds: float, beat_every: float | None) -> bytes:
    frames = _tone_frames(seconds, RATE, hertz=110)
    if beat_every is not None:
        frames = _with_knocks(frames, RATE, 0.3, beat_every)
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(frames)
    return out.getvalue()


def test_the_beats_of_a_steady_track_are_found() -> None:
    beats = find_beats(track(10, 0.5))

    assert beats is not None
    expected = [round(0.3 + 0.5 * n, 3) for n in range(20)]
    assert len(beats) == len(expected)
    assert all(abs(found - want) <= 1 / 30 for found, want in zip(beats, expected, strict=True))


def test_loud_offbeat_hits_do_not_pull_the_tracker_to_two_thirds_of_the_tempo() -> None:
    seconds = 18
    period = 60 / 105
    beats = [0.3 + index * period for index in range(31)]
    accents = [0.3 + 0.65 * period + index * 1.5 * period for index in range(21)]
    samples = array.array(
        "h", (round(1966 * math.sin(2 * math.pi * 110 * i / RATE)) for i in range(seconds * RATE))
    )
    for hits, amplitude, hertz in ((beats, 0.3, 175), (accents, 0.8, 2900)):
        for hit in hits:
            start = round(hit * RATE)
            for i in range(round(0.035 * RATE)):
                t = i / RATE
                samples[start + i] += round(
                    32767 * amplitude * math.exp(-100 * t) * math.sin(2 * math.pi * hertz * t)
                )
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        file.writeframes(samples.tobytes())

    found = find_beats(out.getvalue())

    assert found is not None
    assert 60 / statistics.median(b - a for a, b in itertools.pairwise(found)) == pytest.approx(
        105, abs=3
    )
    assert sum(any(abs(hit - beat) <= 0.04 for beat in found) for hit in beats) >= 30
    assert all(min(abs(hit - beat) for hit in beats) <= 0.04 for beat in found)


def test_a_held_tone_has_no_beat() -> None:
    assert find_beats(track(10, None)) is None


def test_continuous_noise_has_no_beat() -> None:
    rate = 22050
    samples = np.random.default_rng(1136).uniform(-6553, 6553, rate * 9).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        file.writeframes(samples.tobytes())

    assert find_beats(out.getvalue()) is None


def test_the_music_length_is_read_or_none_when_ffmpeg_cant_read_it() -> None:
    music = ProducedItem(file=file_store.save("track.wav", track(8, 0.5)))
    unreadable = ProducedItem(file=file_store.save("music.mp3", b"not music"))

    for through in (4, 16):
        timing = music_length(music, through=through)
        assert timing is not None and timing.seconds == pytest.approx(8, abs=0.05)
    assert music_length(unreadable, through=16) is None
