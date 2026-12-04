"""Finding a track's beats and putting every cut on one (#773): pure logic, and the music
decoded by ffmpeg."""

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
from jobs.beats import find_beats, music_beats, on_the_beat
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


GRID = [round(0.3 + 0.6 * n, 3) for n in range(22)]


@pytest.mark.parametrize(
    ("planned", "held", "beats", "lengths", "off_beat"),
    [
        # Each cut on the beat nearest its planned place.
        ([4, 5, 4], [5, 5, 5], GRID, [3.9, 4.8, 4.2], []),
        # A cut never past what its clip holds: scene 1's nearest beat, 4.5, is past 4.2.
        ([4.3, 4], [4.2, 5], GRID, [3.9, 4.2], []),
        # A scene planned shorter than a beat still keeps one.
        ([0.1, 4], [5, 5], GRID, [0.9, 3.0], []),
        # A short clip shortens the ad: the scenes after it keep their planned lengths.
        ([4, 5, 4], [2, 10, 10], GRID, [1.5, 5.4, 4.2], []),
        # Past the last beat, a scene keeps its planned length, off the beat.
        ([4, 5], [5, 5], GRID[:7], [3.9, 5], [1]),
    ],
)
def test_every_cut_lands_on_the_beat_nearest_its_planned_place(
    planned: list[float],
    held: list[float],
    beats: list[float],
    lengths: list[float],
    off_beat: list[int],
) -> None:
    assert on_the_beat(planned, held, beats) == (lengths, off_beat)


def test_only_the_footage_moves_to_beats_around_a_fixed_text_cut() -> None:
    assert on_the_beat(
        [1.2, 1.1, 1.2], [2, 1.1, 2], [0.75, 1.5, 2.25, 3, 3.75], fixed=[False, True, False]
    ) == ([1.5, 1.1, 1.15], [])


def test_music_ffmpeg_cant_read_has_no_beats_and_says_why() -> None:
    from types import SimpleNamespace

    from adforge import file_store
    from jobs.beats import music_beats

    music = SimpleNamespace(file=file_store.save("music.mp3", b"not music"))

    found = music_beats(music)  # type: ignore[arg-type]

    assert found.times is None and "ffmpeg couldn't read the music" in found.missing


@pytest.mark.parametrize(("repeat", "last_beat"), [(False, 7.8), (True, 15.8)])
def test_a_short_track_has_beats_past_its_end_only_when_the_ad_repeats_it(
    repeat: bool, last_beat: float
) -> None:
    music = ProducedItem(file=file_store.save("short-track.wav", track(8, 0.5)))

    found = music_beats(music, through=16, repeat=repeat)

    assert found.times is not None
    assert max(found.times) == pytest.approx(last_beat, abs=1 / 30)
