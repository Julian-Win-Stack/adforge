"""How fast the presenter speaks: the speed every line and clip length is planned at, and
the speed a filmed clip really spoke at, measured from its transcript. Pure: no database,
so the planner's wording, the length checks and the clip lengths all read the same numbers.
"""

import math
from collections.abc import Mapping, Sequence
from typing import Any

# H3 speaks its own lines at a natural ad pace: every length check plans for this speed
# (spec #401; round 11's clips spoke 1.93 to 2.10 words a second, too slow for an ad).
FIXED_WORDS_PER_SECOND = 2.8
# Mention a short line to the Producer so it can consider the pause that remains.
SHORT_SPEECH_SECONDS = 4
LONGEST_BROLL_LINE_SECONDS = 14
# Each clip plays this long after its line, for the action after the last word, and is
# rounded up to whole seconds, at least SHORTEST_SPOKEN_CLIP_SECONDS and at most
# LONGEST_CLIP_SECONDS. No more: padding is time H3 stretches her speech over.
SECONDS_AFTER_THE_LINE = 0.6
SECONDS_PAST_THE_ACTION = 0.5
SHORTEST_CLIP_SECONDS = 3
SHORTEST_SPOKEN_CLIP_SECONDS = 5
LONGEST_CLIP_SECONDS = 15
# One end-card length for every ad, copied from Creatify's 15-second ads (cards of 2.9 to
# 3.8 s, 3.4 on average): the default, and the range the Producer may choose from.
END_CARD_SECONDS = 3.4
MIN_END_CARD_SECONDS = 2.5
MAX_END_CARD_SECONDS = 4
# The plan's allowance above its requested length.
LENGTH_ALLOWANCE_SECONDS = 3


# An ad the owner gave no length is as long as its shots need, within these bounds.
SHORTEST_AD = 15
LONGEST_AD = 30
# PositiveSmallIntegerField storage limit for the ad's target.
MAX_AD_TARGET_SECONDS = 32_767
# In a job's saved choice: True when the owner set the ad's length, False when the length
# is what the idea's plan needs. Absent on choices saved before the Ideas card offered the
# length the idea needs; their length stays fixed.
OWNER_LENGTH = "length_by_owner"


def own_ad_seconds(cuts: float) -> int:
    """An ad's own length in whole seconds: its cuts and the end card's default."""
    return math.floor(cuts + END_CARD_SECONDS + 0.5)


def set_length_near(seconds: int) -> int | None:
    """The set length (about 15 or about 30) the owner reads an ad of `seconds` as, or None for
    one further out. The page words the length step the same way (PlanCard.tsx:lengthStep)."""
    if not (
        SHORTEST_AD - LENGTH_ALLOWANCE_SECONDS <= seconds <= LONGEST_AD + LENGTH_ALLOWANCE_SECONDS
    ):
        return None
    return min(SHORTEST_AD, LONGEST_AD, key=lambda length: abs(length - seconds))


def length_problem(seconds: float, said: str) -> str | None:
    """What to change when an ad the owner gave no length for is outside 15 to 30 seconds."""
    if seconds < SHORTEST_AD:
        return (
            f"{said} {seconds:g} seconds, under {SHORTEST_AD}. "
            "Add a shot the story needs, not a slower one."
        )
    if seconds > LONGEST_AD:
        return (
            f"{said} {seconds:g} seconds, over {LONGEST_AD}. "
            "Drop a shot that repeats another, or join two."
        )
    return None


def h3_clip_seconds(word_count: int) -> int:
    """Whole clip length, including the action after the line. Refuse a line longer than
    H3 can speak instead of silently cutting its words."""
    if word_count < 0:
        raise ValueError("A word count cannot be negative.")
    seconds = word_count / FIXED_WORDS_PER_SECOND
    if seconds > LONGEST_BROLL_LINE_SECONDS:
        raise ValueError(f"The line takes more than {LONGEST_BROLL_LINE_SECONDS} seconds to say.")
    # Rounded first, so a float sum such as 5.0000000001 isn't rounded up a whole second.
    whole = math.ceil(round(seconds + SECONDS_AFTER_THE_LINE, 6))
    return min(LONGEST_CLIP_SECONDS, max(SHORTEST_SPOKEN_CLIP_SECONDS, whole))


def h3_planned_clip_seconds(seconds: float, *, spoken: bool = False) -> int:
    """Whole seconds H3 can supply for a clip that will be cut to its planned length."""
    if spoken:
        return min(LONGEST_CLIP_SECONDS, max(SHORTEST_SPOKEN_CLIP_SECONDS, math.ceil(seconds)))
    whole = math.ceil(seconds + SECONDS_PAST_THE_ACTION)
    return min(LONGEST_CLIP_SECONDS, max(SHORTEST_CLIP_SECONDS, whole))


def short_line_finding(words: int) -> str:
    """Report a short spoken line without requiring any minimum number of words."""
    if words / FIXED_WORDS_PER_SECOND >= SHORT_SPEECH_SECONDS:
        return ""
    return (
        f"The line has under {SHORT_SPEECH_SECONDS} seconds of speech. "
        "Allow for the remaining time in the clip."
    )


def h3_line_problem(words: int, *, cut_seconds: float | None = None) -> str:
    """Find a physical speech or planned-cut constraint."""
    try:
        filmed = h3_clip_seconds(words)
    except ValueError as error:
        return str(error)
    if cut_seconds is None or not 0 < cut_seconds <= LONGEST_CLIP_SECONDS:
        return ""
    speech = words / FIXED_WORDS_PER_SECOND
    if speech > cut_seconds:
        return (
            f"The spoken line cannot fit in {cut_seconds:g} seconds. "
            f"It takes about {speech:.2f} seconds to say."
        )
    if cut_seconds > filmed:
        return (
            f"This line makes a {filmed}-second clip. "
            "Shorten the planned cut or give the scene a longer line."
        )
    return ""


def ad_seconds(
    cuts: Sequence[float | None], *, end_card_seconds: float = END_CARD_SECONDS
) -> float | None:
    """Add the end card to the known durations of a plan's cuts."""
    known = [seconds for seconds in cuts if seconds is not None]
    if len(known) != len(cuts) or not all(0 < seconds <= LONGEST_CLIP_SECONDS for seconds in known):
        return None
    return math.fsum(known) + end_card_seconds


def target_length_finding(duration: float | None, target: int | None) -> str:
    """Describe how far a timed plan went over the owner's length allowance."""
    if duration is None or target is None or duration <= target + LENGTH_ALLOWANCE_SECONDS:
        return ""
    return (
        f"The scenes and end card total {duration:g} seconds, "
        f"{duration - target:g} seconds over the {target}-second target."
    )


def most_words_in_a_broll_line(words_per_second: float) -> int:
    """The most words a B-roll line can have and still be said within
    LONGEST_BROLL_LINE_SECONDS."""
    return math.floor(round(LONGEST_BROLL_LINE_SECONDS * words_per_second, 6))


def spoken_pace(words: Sequence[Mapping[str, Any]]) -> float | None:
    """The words a second a clip really spoke: its words over the time from its first word's
    start to its last word's end. None when the transcript has no usable times."""
    if not words:
        return None
    start, end = words[0].get("start"), words[-1].get("end")
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        return None
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        return None
    return round(len(words) / (end - start), 2)
