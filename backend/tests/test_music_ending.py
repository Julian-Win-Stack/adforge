"""Finding a song's own ending and where to join it onto the opening (#1180)."""

import numpy as np
import pytest

from jobs.beat_tracking import track_beats
from jobs.music_ending import (
    BEAT_CROSSFADE_SECONDS,
    FREE_CROSSFADE_SECONDS,
    Ending,
    MusicJoin,
    NoEnding,
    Placement,
    beats_near,
    choose_join,
    find_ending,
)

RATE = 22050
BEAT = 0.5


def _hum(seconds: float, level: float = 0.25) -> np.ndarray:
    times = np.arange(round(seconds * RATE)) / RATE
    return level * np.sin(2 * np.pi * 110 * times)


def _knocks(samples: np.ndarray, *, until: float, every: float = BEAT) -> np.ndarray:
    length = round(0.03 * RATE)
    knock = 0.9 * np.linspace(1, 0, length) * np.where(np.arange(length) % 2, 1.0, -1.0)
    at = 0.0
    while at < until and round(at * RATE) + length < len(samples):
        start = round(at * RATE)
        samples[start : start + length] = knock
        at += every
    return samples


def _hit(ring: float) -> np.ndarray:
    count = round(ring * RATE)
    decay = np.exp(-6.0 * np.arange(count) / count) * np.linspace(1, 0, count)
    return 0.8 * decay * np.sin(2 * np.pi * 660 * np.arange(count) / RATE)


def _song(hit_at: float, ring: float = 4.0, *, knocks: bool = True) -> np.ndarray:
    body = _hum(hit_at)
    if knocks:
        body = _knocks(body, until=hit_at)
    return np.concatenate([body, _hit(ring), np.zeros(RATE)]).astype(np.float32)


def test_a_final_hit_that_rings_out_to_silence_is_the_ending() -> None:
    ending = find_ending(_song(30.0, ring=3.0), RATE)

    assert isinstance(ending, Ending)
    assert ending.hit == pytest.approx(30.0, abs=0.04)
    assert 32.0 <= ending.last_sound <= 33.0


@pytest.mark.parametrize("louder_bar_at", [8.0, 12.0])
def test_a_final_chord_softer_than_the_bars_before_it_is_not_taken_for_an_earlier_peak(
    louder_bar_at: float,
) -> None:
    # Bars of a held hum with one louder bar before the end; the final chord, 3 dB under the
    # hum, rings for 5 s. Walking back from the end reaches the louder bar, but the music
    # keeps playing after it.
    bars = _hum(20.0)
    bars[round(louder_bar_at * RATE) : round((louder_bar_at + 0.4) * RATE)] *= 2
    chord = 0.25 * 10 ** (-3 / 20) * _hit(5.0) / 0.8
    song = np.concatenate([bars, chord, np.zeros(RATE)]).astype(np.float32)

    ending = find_ending(song, RATE)

    assert ending == NoEnding("the music keeps playing after what looks like its final hit")


def test_a_fade_out_with_no_final_hit_has_no_ending() -> None:
    song = _knocks(_hum(30.0), until=30.0)
    song[-6 * RATE :] *= np.linspace(1, 0, 6 * RATE)

    ending = find_ending(song.astype(np.float32), RATE)

    assert ending == NoEnding("the track fades out with no final hit")


def test_a_hit_followed_by_more_loud_music_is_not_the_ending() -> None:
    song = np.concatenate([_song(15.0), _knocks(_hum(12.0), until=12.0)]).astype(np.float32)

    ending = find_ending(song, RATE)

    assert ending == NoEnding("the track stops while it is still playing, with no ring-out")


def test_the_seam_is_on_a_beat_of_both_pieces_and_the_hit_on_the_end_card() -> None:
    song = _song(36.0)
    ending = find_ending(song, RATE)
    assert isinstance(ending, Ending)
    opening = track_beats(song[: 20 * RATE])
    assert opening is not None

    joined = choose_join(
        song,
        RATE,
        0.0,
        ending,
        beats_near(track_beats, song, RATE, ending),
        Placement(
            card_start=12.0, ad_seconds=15.0, opening_beats=opening, cuts=[4.0, 8.0], speech=[]
        ),
    )

    assert isinstance(joined, MusicJoin)
    assert joined.on_beat
    assert joined.crossfade == BEAT_CROSSFADE_SECONDS
    assert joined.hit == pytest.approx(12.0, abs=0.04)
    assert 4 * BEAT - 0.04 <= joined.hit - joined.seam <= 16 * BEAT + 0.04
    assert min(abs(joined.seam - beat) for beat in opening) <= 0.03
    assert (joined.ending_from - 0.03) % BEAT < 0.06 or (joined.ending_from + 0.03) % BEAT < 0.06
    assert joined.seam == pytest.approx(8.0, abs=0.04)  # The scene cut hides the edit.
    assert joined.fade_tail  # The 4 s ring-out runs past the ad's end.


def test_the_seam_is_never_inside_a_spoken_word() -> None:
    song = _song(36.0)
    ending = find_ending(song, RATE)
    assert isinstance(ending, Ending)
    speech = [(4.0, 9.0)]

    joined = choose_join(
        song,
        RATE,
        0.0,
        ending,
        beats_near(track_beats, song, RATE, ending),
        Placement(12.0, 15.0, track_beats(song[: 20 * RATE]), [4.0, 8.0], speech),
    )

    assert isinstance(joined, MusicJoin)
    assert joined.seam >= 9.0 + joined.crossfade / 2
    assert joined.hit == pytest.approx(12.0, abs=0.04)


def test_without_beats_the_seam_is_a_quiet_match_with_a_longer_crossfade() -> None:
    song = _song(36.0, knocks=False)
    ending = find_ending(song, RATE)
    assert isinstance(ending, Ending)

    joined = choose_join(song, RATE, 0.0, ending, None, Placement(12.0, 15.0, None, [], []))

    assert isinstance(joined, MusicJoin)
    assert not joined.on_beat
    assert joined.crossfade == FREE_CROSSFADE_SECONDS
    assert joined.hit == 12.0
    assert 4.0 <= joined.seam <= 10.0


def test_a_short_ring_out_moves_the_hit_to_a_later_beat() -> None:
    song = _song(36.0, ring=1.0)
    ending = find_ending(song, RATE)
    assert isinstance(ending, Ending)
    opening = track_beats(song[: 20 * RATE])

    joined = choose_join(
        song,
        RATE,
        0.0,
        ending,
        beats_near(track_beats, song, RATE, ending),
        Placement(12.0, 15.0, opening, [], []),
    )

    assert isinstance(joined, MusicJoin)
    # The ring-out lasts about 0.8 s, so a hit at 12 would leave over 2 s of silence: it
    # moves to the first beat that leaves no more than half a second.
    assert joined.hit == pytest.approx(14.0, abs=0.05)


def test_a_song_whose_ending_comes_too_soon_has_no_join() -> None:
    song = _song(10.0)
    ending = find_ending(song, RATE)
    assert isinstance(ending, Ending)

    joined = choose_join(song, RATE, 0.0, ending, None, Placement(12.0, 15.0, None, [], []))

    assert joined == NoEnding("the song's ending starts before the part of it the ad plays")
