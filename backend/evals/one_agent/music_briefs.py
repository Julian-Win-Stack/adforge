"""Check the music service requests made in the two timed-brief eval chats."""

import re
from collections.abc import Iterator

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
    r"immediately (?:start|begin|enter|open)|(?:immediate|instant) (?:start|entrance)|"
    r"(?:from|on) (?:the )?(?:very )?first (?:frame|beat)|from frame one)\b",
    re.IGNORECASE,
)
_NO_LEAD_IN = re.compile(
    r"\bno (?:(?:silent|quiet|slow|empty) )?(?:intro|lead[- ]in)\b", re.IGNORECASE
)
_START = re.compile(r"\b(?:starts?|begins?|opens?|kicks? in|plays?)\b", re.IGNORECASE)
_TIME = re.compile(
    r"\b(?:(\d+):([0-5]\d(?:\.\d+)?)|"
    r"(\d+(?:\.\d+)?)\s*(?:s|secs?|seconds?)\b|second\s+(\d+(?:\.\d+)?))",
    re.IGNORECASE,
)
_OPENING_RANGE = re.compile(
    r"\b0(?:\.0+)?\s*[-–—]\s*\d+(?:\.\d+)?\s*(?:s|secs?|seconds?)\b", re.IGNORECASE
)
_ACTION = re.compile(
    r"\b(?:adds?|bring(?:s)? in|builds?|changes?|cuts?|drops?|enters?|"
    r"fades?|joins?|kicks? in|layers?|lifts?|picks? up|pulls? back|"
    r"resolves?|returns?|stops?|strips?|swells?|switch(?:es)?)\b",
    re.IGNORECASE,
)

_CLAUSE = re.compile(r"(?<=[.!?])\s+|[;\n]")
_NEXT_DIRECTIVE = re.compile(
    r"\b(?:but|then)\b|,(?=\s*(?:add|bring|start|play|open|just)\b)", re.IGNORECASE
)
_NEGATION = re.compile(
    r"\b(?:no|not|never|without|avoid|omit|exclude|skip|leave out|rather than|"
    r"(?:do|does|should|must|wo)n['’]t)\b",
    re.IGNORECASE,
)
_SILENCED = re.compile(
    r"\s+(?:(?:(?:stay|remain|is|are|be)s?\s+)?(?:silent|inaudible|muted|off)\b|"
    r"(?:do(?:es)?|will|should|must)\s+not\b|(?:aren't|isn't|don't|doesn't|won't)\b)",
    re.IGNORECASE,
)


def _affirmed(clause: str, pattern: re.Pattern[str]) -> Iterator[re.Match[str]]:
    for match in pattern.finditer(clause):
        directive = _NEXT_DIRECTIVE.split(clause[: match.start()])[-1]
        if not _NEGATION.search(directive) and not _SILENCED.match(clause[match.end() :]):
            yield match


def _instruments(brief: str) -> set[str]:
    return {
        match[1].casefold()
        for clause in _CLAUSE.split(brief)
        for match in _affirmed(clause, _INSTRUMENT)
    }


def _seconds(match: re.Match[str]) -> float:
    minutes, clock_seconds, numbered_seconds, ordinal_seconds = match.groups()
    if minutes is not None:
        return 60 * int(minutes) + float(clock_seconds)
    return float(numbered_seconds or ordinal_seconds)


def is_timed_music_brief(brief: str) -> bool:
    no_lead_in = bool(_NO_LEAD_IN.search(brief))
    starts_immediately = False
    has_timed_change = False
    for clause in _CLAUSE.split(brief):
        times = [_seconds(mark) for mark in _TIME.finditer(clause)]
        if any(_affirmed(clause, _INSTRUMENT)):
            starts_immediately |= (
                0 in times
                or bool(_OPENING_RANGE.search(clause))
                or any(_affirmed(clause, _IMMEDIATE))
                or (no_lead_in and not times and any(_affirmed(clause, _START)))
            )
        if any(second > 0 for second in times) and any(_affirmed(clause, _ACTION)):
            has_timed_change = True
    return starts_immediately and has_timed_change


def distinct_instruments(first: str, second: str) -> bool:
    first_instruments = _instruments(first)
    second_instruments = _instruments(second)
    return bool(
        first_instruments and second_instruments and first_instruments != second_instruments
    )
