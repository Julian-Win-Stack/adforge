"""Read a duration when the shop owner clearly gives it as an ad instruction."""

import re

_UNITS = r"[ -]*(?:seconds?|secs?|s)\b"
_ABOUT_AD = re.compile(
    rf"\b(\d{{1,5}}){_UNITS}\s+(?:ad|video|cut|clip)\b"
    rf"|\b(?:ad|video|cut|clip)\s+(?:(?:should be|to be|for|of|at|lasting|lasts)\s+)?"
    rf"(?:about\s+)?(\d{{1,5}}){_UNITS}",
    re.IGNORECASE,
)
_AFTER_CARD = re.compile(
    r"^\s*(?:yes[, ]+|go ahead[, ]+|please\s+)?"
    r"(?:make (?:it|that)\s+|go with\s+|let['’]s do\s+)?"
    r"(\d{1,5})"
    rf"(?:{_UNITS})?(?:\s+(?:instead|please))*[.!\s]*$",
    re.IGNORECASE,
)
_DECLINED = re.compile(r"\b(?:do not|don['’]t|not|never|no)\b", re.IGNORECASE)
_REQUEST = re.compile(
    r"\b(?:make|create|give|shoot|record|want|need|film|please|should be|should last)\b",
    re.IGNORECASE,
)


def owner_ad_duration(text: str, *, answering_card: bool = False) -> int | None:
    """Read explicit media lengths and, on a length card, a short reply such as ‘make it 30’."""
    durations = {
        int(before or after)
        for sentence in re.split(r"[.!?\n]", text)
        if _REQUEST.search(sentence) and not _DECLINED.search(sentence)
        for before, after in _ABOUT_AD.findall(sentence)
    }
    if answering_card and (short := _AFTER_CARD.fullmatch(text)):
        durations.add(int(short[1]))
    if len(durations) != 1:
        return None
    (seconds,) = durations
    return seconds if 1 <= seconds <= 32_767 else None
