"""Verify the owner words that give a product shot priority over the default checks."""

import re

from jobs.models import Job
from jobs.plan_form import ShotPermission

from . import owner_quotes
from .loop import Refused
from .models import ToolCall

_DIRECTION = re.compile(
    r"^(?:please\s+|(?:can|could|would)\s+you\s+|(?:i|we)\s+want\s+(?:you\s+)?to\s+|let's\s+)?"
    r"(?:use|keep|start|film|shoot|show|repeat|leave|make|put)\b",
    re.IGNORECASE,
)
_SHORT_REQUEST = re.compile(
    r"^(?:(?:i|we)\s+(?:want|would like)\s+|(?:i|we)'d\s+like\s+|just\s+)?"
    r"(?:this|that|the same|a plain)\s+(?:photo|picture|view|angle|background)"
    r"(?:\s+twice|\s+(?:for|in|on)\b[^.!?]+)?(?:,?\s+please)?[.!?]*$",
    re.IGNORECASE,
)
# Asks for a plain shop photo or plain background as the setting; the bare words "background",
# "place" or "surface" also describe an ordinary shot, so they ask for nothing alone.
_SETTING = re.compile(
    r"\b(?:plain|studio|white|blank|seamless)\s+(?:\w+\s+){0,2}"
    r"(?:photo|picture|image|background|backdrop|setting)\b"
    r"|\b(?:shop|product|original|catalog(?:ue)?|listing)\s+(?:photo|picture|image)s?\b"
    r"|\b(?:this|that|my|our|the same)\s+(?:exact\s+)?(?:photo|picture|image)\b"
    r"|\b(?:photo|picture|image)\s+#?\d+\b"
    r"|\bstudio\b",
    re.IGNORECASE,
)
_REPEATED = re.compile(
    r"\b(?:same|identical|repeat)\s+(?:\w+\s+){0,3}(?:view|angle|framing|photo|shot|scene)\b",
    re.IGNORECASE,
)
_REPEATED_SCOPE = re.compile(r"\b(?:twice|both|again|repeat|same (?:view|angle|photo) as)\b", re.I)
_STATIC = re.compile(
    r"\b(?:no (?:movement|motion)|only (?:the )?camera|camera only|"
    r"(?:still|static|stationary) (?:shot|scene)|"
    r"(?:shot|scene|frame|everything)(?:\s+\w+){0,5}\s+(?:still|static|stationary))\b",
    re.IGNORECASE,
)
_NEGATED = re.compile(r"\b(?:don't|do not|never|avoid)\b", re.IGNORECASE)
_ADS = re.compile(r"\bad\s+#?(\d+)\b", re.I)
_SCENES = re.compile(r"\b(?:scenes?|shots?)\s+#?(\d+(?:(?:,\s*|\s+and\s+)#?\d+)*)\b", re.I)
_PHOTOS = re.compile(r"\b(?:photo|picture)\s+#?(\d+)\b", re.I)


def _numbers(pattern: re.Pattern[str], quote: str) -> set[int]:
    return {
        int(number) for target in pattern.findall(quote) for number in re.findall(r"\d+", target)
    }


GRANTS = (
    "a plain shop photo or plain background as its setting, the same view as another shot, "
    "or a still shot with no movement"
)
LEFT_OUT = (
    "Left out owner_shot_quote because it asks for none of the three things it can allow: "
    f"{GRANTS}."
)


def asked_for(direction: str, *, scene: int, photo: int | None) -> ShotPermission:
    """What the quote's words ask for this shot, before checking whose words they are."""
    scenes = _numbers(_SCENES, direction)
    photos = _numbers(_PHOTOS, direction)
    permission = ShotPermission(0)
    if _SETTING.search(direction) and (not photos or photo in photos):
        permission |= ShotPermission.SETTING
    if (
        _REPEATED.search(direction)
        and (len(scenes) > 1 or _REPEATED_SCOPE.search(direction))
        and (not photos or photo in photos)
    ):
        permission |= ShotPermission.REPEAT_VIEW
    if _STATIC.search(direction):
        permission |= ShotPermission.STILL_MOTION
    return permission


def checked(call: ToolCall, quote: str, *, job: Job, scene: int, photo: int | None) -> int:
    """Verify the owner sentence and return only the permissions it gives this shot. A quote
    asking for none of them gives nothing and is left out (see `left_out`), not refused."""
    if not quote.strip():
        return 0
    quote = quote.strip()
    direction = quote.replace("’", "'")
    permission = asked_for(direction, scene=scene, photo=photo)
    if not permission:
        return 0
    message = (
        "Quote the owner's exact request for this shot, or clear owner_shot_quote. "
        f"It can only allow {GRANTS}, when the owner's own sentence asks for it."
    )
    if (
        call.read_up_to is None
        or _NEGATED.search(direction)
        or not (_DIRECTION.match(direction) or _SHORT_REQUEST.fullmatch(direction))
    ):
        raise Refused(message)
    ads = _numbers(_ADS, direction)
    scenes = _numbers(_SCENES, direction)
    if (ads and job.number not in ads) or (scenes and scene not in scenes):
        raise Refused(message)
    sources = owner_quotes.owner_sentence_sources(call.session, quote, through=call.read_up_to)
    if not any(
        (source.step_ad or (job.number if ads else 1)) == job.number
        and source.step_scene in (None, scene)
        for source in sources
    ):
        raise Refused(message)
    return int(permission)


def left_out(quote: str, permissions: int) -> bool:
    """Whether `checked` left out a filled quote because it asked for nothing it can allow."""
    return bool(quote.strip()) and not permissions
