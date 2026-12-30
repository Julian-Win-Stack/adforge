"""Clothes on the Ideas card: which chats are told about the clothes ad, and how it and an older
chat's try-on are marked. Their words are in jobs/clothes_ad_notes.py and jobs/try_on_notes.py."""

from collections.abc import Iterable
from typing import Any

from chat.models import Session
from gateway.models import ModelCall
from jobs import page_text
from jobs.clothes_ad import CLOTHES_AD, LONGER_SHOTS, has_longer_shots, is_clothes_ad

# What a try-on idea's story_shape holds on a saved card.
TRY_ON = "try-on"


def sells_clothes(session: Session | None) -> bool:
    """Whether the step that read the product page said it sells clothes a person wears."""
    if session is None:
        return False
    output = (
        ModelCall.objects.filter(job__session=session, purpose=page_text.PURPOSE)
        .order_by("pk")
        .values_list("output", flat=True)
        .last()
    )
    return isinstance(output, dict) and output.get("clothes_worn") is True


def mark(idea: dict[str, Any], session: Session | None) -> dict[str, Any]:
    """The saved idea, its story_shape set to CLOTHES_AD or TRY_ON when the Producer wrote it as
    one. The Producer's form is the same for every product, so it says so in `kind`."""
    kind = str(idea.get("kind", "")).strip().casefold().replace(" ", "-")
    for shape in (CLOTHES_AD, TRY_ON):
        if kind.startswith(shape) and sells_clothes(session):
            idea["story_shape"] = shape
            if shape == CLOTHES_AD:
                idea[LONGER_SHOTS] = True
    return idea


def holds_older_clothes_ad(ideas: Iterable[dict[str, Any] | str]) -> bool:
    """Whether one of a card's ideas is a clothes ad saved before its shots got longer."""
    return any(is_clothes_ad(idea) and not has_longer_shots(idea) for idea in ideas)


def is_try_on(idea: dict[str, Any] | None) -> bool:
    return idea is not None and idea.get("story_shape") == TRY_ON
