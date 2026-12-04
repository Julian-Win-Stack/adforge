"""End the ad's music on its song's own final hit, under the end card (#1180).

The music model writes a whole song, about two minutes long, whatever length was asked
for, and the song has a real ending: a final hit or chord that rings out to silence. The ad
plays the song's opening, then joins the song's ending onto it on a beat (capping the
track, as music editors call it), so the final hit lands as the end card starts.

Everything here is pure: it reads samples and times and returns where to join.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import librosa
import numpy as np

# Levels are measured over windows this long, in seconds.
LEVEL_WINDOW = 0.1
# Quieter than this, in dB below full scale, counts as silence.
SILENT_DB = -60.0
# Walking back from the song's last sound, a rise of this much (dB) on the way forward is
# an attack: the final hit is the last attack before the song decays to silence.
ATTACK_DB = 4.0
# The final hit is about as loud as the song: no more than this under its usual level.
HIT_UNDER_SONG_DB = 10.0
# The ring-out falls toward silence: the last sound is this far under the hit.
RING_FALLS_DB = 20.0
# The final hit rises from the music before it to its loudest within this long.
HIT_RISE_SECONDS = 0.5
# While still loud, a ring-out falls at least this much over each span of this long.
RING_FALL_PER_SPAN_DB = 3.0
RING_FALL_SPAN_SECONDS = 3.0
SHORTEST_RING_SECONDS = 0.3
LONGEST_RING_SECONDS = 15.0
# How far before the hit the onset that starts it is looked for.
HIT_ONSET_SEARCH_SECONDS = 1.0
ONSET_HOP = 256
# The ad ends on no more silence than this after the ring-out.
MOST_END_SILENCE = 0.5
# A ring-out that runs past the ad's end fades over the ad's last second.
TAIL_FADE_SECONDS = 1.0
# The seam lies one to four bars before the hit.
SEAM_BEATS = (4, 16)
# A beat of one piece matches a beat of the other this closely.
BEAT_MATCH_SECONDS = 0.04
BEAT_CROSSFADE_SECONDS = 0.05
# Without beats the seam lies this many seconds before the hit, at the quietest match.
FREE_SEAM_SECONDS = (2.0, 8.0)
FREE_SEAM_STEP = 0.05
FREE_CROSSFADE_SECONDS = 0.25
# A picture cut this close to a candidate hides the music edit.
ON_CUT_SECONDS = 0.04
# A seam on a scene cut wins over a better sound match elsewhere (a match scores 0 to 1).
ON_CUT_BONUS = 0.5
# The ending's lead-in is read from this far before the hit when finding its beats.
ENDING_BEATS_BEFORE_HIT = 24.0
# The seam keeps this far from any spoken word.
SPEECH_MARGIN_SECONDS = 0.05


@dataclass(frozen=True)
class Ending:
    """A song's own ending: when its final hit starts and its last sound, in song seconds."""

    hit: float
    last_sound: float

    @property
    def ring(self) -> float:
        return self.last_sound - self.hit

    def record(self) -> dict[str, float]:
        return {"hit": round(self.hit, 3), "last_sound": round(self.last_sound, 3)}


@dataclass(frozen=True)
class NoEnding:
    """Why a track has no ending the ad can use."""

    why: str

    def record(self) -> dict[str, str]:
        return {"missing": self.why}


def ending_of(record: dict[str, object] | None) -> Ending | NoEnding | None:
    """The ending saved with a track, or None when it was never looked for."""
    if not record:
        return None
    if "missing" in record:
        return NoEnding(str(record["missing"]))
    hit, last_sound = record["hit"], record["last_sound"]
    assert isinstance(hit, int | float) and isinstance(last_sound, int | float)
    return Ending(float(hit), float(last_sound))


def levels(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """The level in dB of each LEVEL_WINDOW of `samples`."""
    size = round(LEVEL_WINDOW * sample_rate)
    count = len(samples) // size
    windows = samples[: count * size].reshape(count, size).astype(np.float64)
    return 20 * np.log10(np.sqrt((windows**2).mean(axis=1)) + 1e-12)


def find_ending(samples: np.ndarray, sample_rate: int) -> Ending | NoEnding:
    """The attack of the song's last decay to silence, if it has a usable one: the hit is
    about as loud as the song, the level after it falls toward silence, and nothing after it
    is as loud as the hit."""
    level = levels(samples, sample_rate)
    sounding = np.flatnonzero(level > SILENT_DB)
    if len(sounding) < 2:
        return NoEnding("the track is silent")
    song = float(np.median(level[sounding]))
    last = int(sounding[-1])
    top = start = last
    while start > 0 and level[start - 1] >= level[top] - ATTACK_DB:
        start -= 1
        if level[start] > level[top]:
            top = start
    peak = float(level[top])
    last_sound = (last + 1) * LEVEL_WINDOW
    if peak < song - HIT_UNDER_SONG_DB:
        return NoEnding("the track fades out with no final hit")
    if float(level[last]) > peak - RING_FALLS_DB:
        return NoEnding("the track stops while it is still playing, with no ring-out")
    # A real ring-out falls away: halfway through it the level is well under the hit, and
    # nothing after the hit rises again like a new note. A final chord softer than the bars
    # before it can't be told from them by level, so the walk would land in those bars.
    if (top - start) * LEVEL_WINDOW > HIT_RISE_SECONDS or _keeps_playing(level, top, last, peak):
        return NoEnding("the music keeps playing after what looks like its final hit")
    hit = _hit_onset(samples, sample_rate, top * LEVEL_WINDOW)
    ring = last_sound - hit
    if ring < SHORTEST_RING_SECONDS:
        return NoEnding("the track's last sound is too short to be a final hit")
    if ring > LONGEST_RING_SECONDS:
        return NoEnding("the track fades out slowly with no final hit")
    return Ending(round(hit, 3), round(last_sound, 3))


def _keeps_playing(level: np.ndarray, top: int, last: int, peak: float) -> bool:
    """Whether the music after the loudest moment of the walk does anything but fall away:
    a new note rising again, or a stretch that holds its level while still loud. A final
    chord softer than the bars before it can't be told from them by level, so the walk back
    lands in those bars, and this is how that shows."""
    after = level[top + 1 : last + 1]
    if not len(after):
        return False
    if float((after - np.minimum.accumulate(after)).max()) > ATTACK_DB:
        return True
    span = round(RING_FALL_SPAN_SECONDS / LEVEL_WINDOW)
    smooth = np.convolve(level, np.ones(5) / 5, mode="same")
    start = top + round(0.3 / LEVEL_WINDOW)
    return any(
        smooth[index] > peak - RING_FALLS_DB
        and smooth[index + span] > smooth[index] - RING_FALL_PER_SPAN_DB
        for index in range(start, last - span)
    )


def _hit_onset(samples: np.ndarray, sample_rate: int, peak: float) -> float:
    begin = max(0, round((peak - HIT_ONSET_SEARCH_SECONDS) * sample_rate))
    end = min(len(samples), round((peak + 1.5 * LEVEL_WINDOW) * sample_rate))
    onsets = librosa.onset.onset_detect(
        y=np.ascontiguousarray(samples[begin:end], dtype=np.float32),
        sr=sample_rate,
        hop_length=ONSET_HOP,
        backtrack=True,
        units="time",
    )
    return begin / sample_rate + float(onsets[-1]) if len(onsets) else peak


@dataclass(frozen=True)
class MusicJoin:
    """How the ad's music is built from one song: its opening from `lead` (the first sound)
    until the `seam` on the ad clock, then its ending, crossfaded over `crossfade` seconds
    centred on the seam, so the final hit plays at ad second `hit`."""

    lead: float
    seam: float
    ending_from: float
    crossfade: float
    hit: float
    on_beat: bool
    fade_tail: bool

    def record(self) -> dict[str, float | bool]:
        return {
            "hit": round(self.hit, 3),
            "seam": round(self.seam, 3),
            "ending_from": round(self.ending_from, 3),
            "on_beat": self.on_beat,
        }


@dataclass(frozen=True)
class Placement:
    """What the ad offers the join: when the end card starts and the ad ends, the opening's
    beats and the scene cuts on the ad clock, and when someone talks."""

    card_start: float
    ad_seconds: float
    opening_beats: Sequence[float] | None
    cuts: Sequence[float]
    speech: Sequence[tuple[float, float]]


def choose_join(
    samples: np.ndarray,
    sample_rate: int,
    lead: float,
    ending: Ending,
    ending_beats: Sequence[float] | None,
    ad: Placement,
) -> MusicJoin | NoEnding:
    """Where the opening hands over to the ending. The hit plays on the end card's first
    frame, or on the first later beat that leaves no more than MOST_END_SILENCE of silence.
    The seam lies one to four bars before the hit, on a beat of both pieces when beats were
    found, where their sound matches best; otherwise at the quietest match a few seconds
    before. A seam on a scene cut is preferred, and one inside a spoken word is never used."""
    hit_at = _hit_time(ending, ad)
    offset = ending.hit - hit_at
    if offset <= lead + hit_at:
        return NoEnding("the song's ending starts before the part of it the ad plays")
    features = _Features(samples, sample_rate)

    def opening_at(second: float) -> float:
        return lead + second

    def allowed(seam: float, crossfade: float) -> bool:
        half = crossfade / 2 + SPEECH_MARGIN_SECONDS
        return seam - crossfade / 2 > 0 and not any(
            start - half < seam < end + half for start, end in ad.speech
        )

    def on_cut(seam: float) -> bool:
        return any(abs(seam - cut) <= ON_CUT_SECONDS for cut in ad.cuts)

    beats = list(ad.opening_beats or [])
    if len(beats) >= 2 and ending_beats:
        period = float(np.median(np.diff(beats)))
        best: tuple[float, float, float] | None = None
        for beat in beats:
            count = (hit_at - beat) / period
            if not SEAM_BEATS[0] - 0.5 <= count <= SEAM_BEATS[1] + 0.5:
                continue
            if not allowed(beat, BEAT_CROSSFADE_SECONDS):
                continue
            wanted = beat + offset
            nearest = min(ending_beats, key=lambda song_beat: abs(song_beat - wanted))
            if abs(nearest - wanted) > BEAT_MATCH_SECONDS:
                continue
            score = features.match(opening_at(beat), nearest, period)
            # Prefer a scene cut, a whole number of bars, a nearer seam, and the pair that
            # puts the hit closest to its place.
            score += ON_CUT_BONUS * on_cut(beat) + 0.05 * (round(count) % 4 == 0) - 0.005 * count
            score -= 2 * abs(nearest - wanted)
            if best is None or score > best[0]:
                best = (score, beat, nearest)
        if best is not None:
            _, seam, ending_from = best
            return MusicJoin(
                lead=lead,
                seam=seam,
                ending_from=ending_from,
                crossfade=BEAT_CROSSFADE_SECONDS,
                hit=round(ending.hit - (ending_from - seam), 3),
                on_beat=True,
                fade_tail=hit_at + ending.ring > ad.ad_seconds,
            )
    candidates = [
        round(hit_at - back, 3)
        for back in np.arange(FREE_SEAM_SECONDS[0], FREE_SEAM_SECONDS[1] + 1e-9, FREE_SEAM_STEP)
        if allowed(hit_at - back, FREE_CROSSFADE_SECONDS)
    ]
    if not candidates:
        return NoEnding("there was no room before the end card for the song's ending to join")

    def free_score(seam: float) -> float:
        quiet = features.level(opening_at(seam)) + features.level(seam + offset)
        return (
            features.match(opening_at(seam), seam + offset, 0.5)
            - 0.01 * quiet
            + (ON_CUT_BONUS * on_cut(seam))
        )

    seam = max(candidates, key=free_score)
    return MusicJoin(
        lead=lead,
        seam=seam,
        ending_from=round(seam + offset, 3),
        crossfade=FREE_CROSSFADE_SECONDS,
        hit=round(hit_at, 3),
        on_beat=False,
        fade_tail=hit_at + ending.ring > ad.ad_seconds,
    )


def _hit_time(ending: Ending, ad: Placement) -> float:
    latest_silence_start = ad.ad_seconds - MOST_END_SILENCE
    if ad.card_start + ending.ring >= latest_silence_start:
        return ad.card_start
    want = latest_silence_start - ending.ring
    later = [beat for beat in ad.opening_beats or () if want <= beat <= ad.ad_seconds]
    return min(later) if later else round(want, 3)


class _Features:
    """Loudness and chords around a moment of the song, to compare two moments."""

    def __init__(self, samples: np.ndarray, sample_rate: int) -> None:
        self.samples = samples
        self.rate = sample_rate

    def _piece(self, second: float, seconds: float) -> np.ndarray:
        begin = max(0, round(second * self.rate))
        return np.ascontiguousarray(
            self.samples[begin : begin + max(1, round(seconds * self.rate))], dtype=np.float32
        )

    def level(self, second: float, seconds: float = 0.2) -> float:
        piece = self._piece(second - seconds / 2, seconds)
        return float(20 * np.log10(np.sqrt(np.mean(piece.astype(np.float64) ** 2)) + 1e-12))

    def _chroma(self, second: float, seconds: float) -> np.ndarray:
        piece = self._piece(second, seconds)
        if len(piece) < 2048:
            return np.zeros(12)
        chroma = librosa.feature.chroma_stft(y=piece, sr=self.rate, n_fft=2048, hop_length=512)
        return np.asarray(chroma.mean(axis=1))

    def match(self, first: float, second: float, span: float) -> float:
        """How alike the song sounds around two moments, from about 0 to 1: the chords and
        loudness just before and just after each."""
        score = 0.0
        for start in (-span, 0.0):
            one, two = self._chroma(first + start, span), self._chroma(second + start, span)
            norm = float(np.linalg.norm(one) * np.linalg.norm(two))
            score += float(one @ two) / norm if norm else 0.0
        loudness = abs(self.level(first, span) - self.level(second, span))
        return score / 2 - 0.02 * loudness


def beats_near(
    track_beats: Callable[[np.ndarray], list[float] | None],
    samples: np.ndarray,
    sample_rate: int,
    ending: Ending,
) -> list[float] | None:
    """The beats of the ending's lead-in, in song seconds."""
    begin = max(0, round((ending.hit - ENDING_BEATS_BEFORE_HIT) * sample_rate))
    end = min(len(samples), round((ending.hit + 0.5) * sample_rate))
    found = track_beats(samples[begin:end])
    if found is None:
        return None
    return [round(begin / sample_rate + beat, 3) for beat in found]
