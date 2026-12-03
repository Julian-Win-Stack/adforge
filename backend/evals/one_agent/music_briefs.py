"""Check the music service requests made in the two timed-brief eval chats."""

import re

MUSIC_BRIEF_CASES = ("music-brief-star-lantern", "music-brief-pinball-kit")

# Compare instrument names independently of descriptions like "felt" or "muted."
_INSTRUMENT = re.compile(
    r"\b(accordion|banjo|bass|bassoon|bell|castanet|celesta|cello|clarinet|clavinet|"
    r"conga|cymbal|djembe|drum|flute|glockenspiel|gong|guitar|handpan|harmonica|"
    r"harp|harpsichord|horn|kalimba|keyboard|mandolin|marimba|oboe|organ|piano|"
    r"saxophone|shaker|sitar|string|synth|tabla|tambourine|trombone|trumpet|tuba|"
    r"ukulele|vibraphone|viola|violin|woodblock|xylophone)(?:esi[sz]er|es|s)?\b",
    re.IGNORECASE,
)
_IMMEDIATE = re.compile(
    r"\b(?:(?:start|begin|enter|open)s? (?:immediately|at once|right away)|"
    r"immediately (?:start|begin|enter|open)|an? (?:immediate|instant) (?:start|entrance)|"
    r"from (?:the )?(?:very )?first (?:frame|beat)|from frame one|"
    r"no (?:(?:silent|quiet|slow|empty) )?(?:intro|lead[- ]in))\b",
    re.IGNORECASE,
)
_TIME = re.compile(
    r"\b(?:(\d+):([0-5]\d(?:\.\d+)?)|"
    r"(\d+(?:\.\d+)?)\s*(?:s|secs?|seconds?)\b|second\s+(\d+(?:\.\d+)?))",
    re.IGNORECASE,
)
_ACTION = re.compile(
    r"\b(?:adds?|bring(?:s)? in|builds?|changes?|cuts?|drops?|enters?|"
    r"fades?|joins?|kicks? in|layers?|lifts?|picks? up|pulls? back|"
    r"resolves?|returns?|stops?|strips?|swells?|switch(?:es)?)\b",
    re.IGNORECASE,
)


def _seconds(match: re.Match[str]) -> float:
    minutes, clock_seconds, numbered_seconds, ordinal_seconds = match.groups()
    if minutes is not None:
        return 60 * int(minutes) + float(clock_seconds)
    return float(numbered_seconds or ordinal_seconds)


def is_timed_music_brief(brief: str) -> bool:
    if not _INSTRUMENT.search(brief):
        return False
    starts_immediately = bool(_IMMEDIATE.search(brief))
    has_timed_change = False
    for clause in re.split(r"(?<=[.!?])\s+|[;\n]", brief):
        times = [_seconds(mark) for mark in _TIME.finditer(clause)]
        if 0 in times and _INSTRUMENT.search(clause):
            starts_immediately = True
        if any(second > 0 for second in times) and _ACTION.search(clause):
            has_timed_change = True
    return starts_immediately and has_timed_change


def distinct_instruments(first: str, second: str) -> bool:
    first_instruments = set(_INSTRUMENT.findall(first.casefold()))
    second_instruments = set(_INSTRUMENT.findall(second.casefold()))
    return bool(
        first_instruments and second_instruments and first_instruments != second_instruments
    )
