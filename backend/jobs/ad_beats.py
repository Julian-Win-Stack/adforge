"""The beats of an ad's music on the ad's own clock, found once and kept with the track, and
where each cut lands against them. Facts for the Producer: no cut is moved here (ADR 0028)."""

import statistics
from dataclasses import dataclass
from itertools import count, pairwise
from typing import TYPE_CHECKING

from adforge import file_store
from chat.models import Message

from . import notices
from .beats import beats_from_first_sound
from .models import ProducedItem

if TYPE_CHECKING:
    from .work import AdTimeline

# About one frame of the ad: a cut this near a beat is on it.
ON_THE_BEAT_SECONDS = 0.05
# The beats given to the Producer run this far past the ad's length, end card included.
PAST_THE_AD_SECONDS = 4
# A gap this near 2 or 3 usual gaps, in usual gaps, is one the finder skipped a beat in.
SKIPPED_WITHIN = 0.35


def _usual_gap(times: list[float]) -> float:
    """The middle gap: a skipped beat leaves a double one, which would pull a mean."""
    return statistics.median(after - before for before, after in pairwise(times))


def with_skipped_beats(times: list[float]) -> list[float]:
    """The beats with those the finder skipped, for want of a clear hit, spaced evenly in the
    gaps about 2 or 3 times the usual one. A gap of any other length is left as it is."""
    if len(times) < 2:
        return times
    usual = _usual_gap(times)
    filled = times[:1]
    for before, after in pairwise(times):
        gap = after - before
        steps = round(gap / usual)
        if steps in (2, 3) and abs(gap / usual - steps) <= SKIPPED_WITHIN:
            filled += [round(before + gap * step / steps, 3) for step in range(1, steps)]
        filled.append(after)
    return filled


@dataclass(frozen=True)
class TrackBeats:
    """One saved track's beats, in seconds from its first sound, where the ad starts it."""

    # None when the track has no steady beat.
    times: list[float] | None
    track_seconds: float

    @property
    def tempo(self) -> int:
        """Beats a minute."""
        assert self.times is not None
        return round(60 / _usual_gap(self.times))

    def through(self, end: float, *, repeats: bool) -> list[float]:
        """The beats up to `end` seconds of the ad, as the Producer is told them. Past the
        track's end there are beats only when the ad plays the track again."""
        if not self.times or self.track_seconds <= 0:
            return []
        found: list[float] = []
        for play in count() if repeats else range(1):
            begins = play * self.track_seconds
            if begins > end:
                break
            found += [round(begins + beat, 2) for beat in self.times if begins + beat <= end]
        return found


def of_track(music: ProducedItem) -> TrackBeats | None:
    """The track's saved beats, looked for now when nobody has. None when they aren't known
    because looking failed, which is saved too and never said to be a track with no beat."""
    if music.beats is None:
        try:
            times, seconds = beats_from_first_sound(file_store.read(music.file))
        except Exception as error:
            notices.post_notice(
                music.job,
                notices.BEATS_NOT_FOUND,
                f"The beats of music version {music.version} couldn't be looked for "
                f"({type(error).__name__}: {error}), so the Producer isn't told where they are.",
                Message.Level.PROBLEM,
            )
            music.beats = {"failed": type(error).__name__}
        else:
            music.beats = {
                "times": with_skipped_beats(times) if times else times,
                "track_seconds": seconds,
            }
        music.save(update_fields=["beats"])
    return saved(music)


def saved(music: ProducedItem) -> TrackBeats | None:
    if music.beats is None or "failed" in music.beats:
        return None
    return TrackBeats(music.beats["times"], music.beats["track_seconds"])


def timeline_lines(timeline: AdTimeline, music: ProducedItem | None) -> list[str]:
    """The timeline as described, each scene's line followed by where its end lies against
    the beats. The last scene ends where the end card starts, so only that line says it."""
    lines = timeline.describe()
    if music is None or (track := saved(music)) is None:
        return lines
    beats = track.through(timeline.seconds + PAST_THE_AD_SECONDS, repeats=timeline.repeat_music)
    if not beats:
        return lines
    # describe() ends with one line for each scene, then the end card's.
    first = len(lines) - len(timeline.cuts) - 1
    ends = [cut.end for cut in timeline.cuts[:-1]]
    for index, end in enumerate(ends, start=first):
        lines[index] += f" {_landing(end, beats)}"
    lines[-1] += f" {_landing(timeline.end_card_start, beats)}"
    return lines


def _landing(cut: float, beats: list[float]) -> str:
    at = round(cut, 2)
    beat = min(beats, key=lambda each: abs(each - at))
    gap = round(at - beat, 2)
    if abs(gap) <= ON_THE_BEAT_SECONDS:
        return f"This cut is at {at:.2f}, on the beat at {beat:.2f}."
    side = "after" if gap > 0 else "before"
    return f"This cut is at {at:.2f}, {abs(gap):.2f} {side} the beat at {beat:.2f}."
