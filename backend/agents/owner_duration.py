"""Read a duration when the shop owner clearly gives it as an ad instruction."""

import re

_AMOUNT = r"(\d{1,5})"
_UNITS = r"[ -]*(?:seconds?|secs?|s)\b"
_MEDIA = r"(?:ad|advertisement|video|cut|clip)"
_ACTION = r"(?:make|create|shoot|record|film|produce|plan|want|need|would like|i['’]d like|give)"
# A word or two about the video's shape between its length and the word for it.
_SHAPE = r"(?:(?:vertical|horizontal|square|short|long|quick|social|product|video)\s+){0,2}"
_APPROX = r"(?:(?:about|around)\s+)?"
_DIRECTIVE = rf"\b(?:make|keep|set)\s+(?:it|that|(?:the|this|our)\s+{_MEDIA})\s+(?:to\s+)?{_APPROX}"
_REQUESTED = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"(?<!\w){_ACTION}\s+(?:(?:me|us)\s+)?(?:an?\s+)?"
        rf"{_APPROX}{_AMOUNT}{_UNITS}\s+{_SHAPE}{_MEDIA}\b",
        rf"(?<!\w){_ACTION}\s+{_APPROX}{_AMOUNT}{_UNITS}\s+for\s+(?:this|the|our)\s+{_MEDIA}\b",
        rf"\b{_MEDIA}\s+(?:(?:should|must|needs? to|has to)\s+(?:be|last|run for))\s+"
        rf"{_APPROX}{_AMOUNT}{_UNITS}",
        rf"(?<!\w){_ACTION}\s+(?:(?:me|us)\s+)?(?:an?|our|the|this)\s+{_MEDIA}\s+"
        rf"(?:for\s+)?{_APPROX}{_AMOUNT}{_UNITS}",
        rf"{_DIRECTIVE}{_AMOUNT}{_UNITS}",
    )
)
_BARE_DIRECTIVE = re.compile(
    rf"{_DIRECTIVE}{_AMOUNT}(?=\s*(?:$|,|(?:instead|please)\b))", re.IGNORECASE
)
_AFTER_CARD = re.compile(
    r"^\s*(?:yes[, ]+|go ahead[, ]+|please\s+)?"
    r"(?:make (?:it|that)\s+|go with\s+|let['’]s do\s+)?"
    rf"{_APPROX}{_AMOUNT}"
    rf"(?:{_UNITS})?(?:\s+(?:instead|please))*[.!\s]*$",
    re.IGNORECASE,
)
_DECLINED = re.compile(r"\b(?:do not|don['’]t|not|never|no)\b", re.IGNORECASE)


def owner_ad_duration(text: str, *, answering_card: bool = False) -> int | None:
    """Read explicit media lengths and, on a length card, a short reply such as ‘make it 30’."""
    clauses = [
        clause
        for clause in re.split(r"(?<!\d)\.|\.(?!\d)|[!?;\n]", text)
        if not _DECLINED.search(clause)
    ]
    patterns = (*_REQUESTED, _BARE_DIRECTIVE) if answering_card else _REQUESTED
    durations = {
        int(length)
        for clause in clauses
        for pattern in patterns
        for length in pattern.findall(clause)
    }
    if answering_card and (short := _AFTER_CARD.fullmatch(text)):
        durations.add(int(short[1]))
    if len(durations) != 1:
        return None
    (seconds,) = durations
    return seconds if 1 <= seconds <= 32_767 else None
