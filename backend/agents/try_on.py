"""The try-on ad for clothes: which chats are told about it, and how a try-on idea is marked.
Its words are in jobs/try_on_notes.py."""

from typing import Any

from chat.models import Session
from gateway.models import ModelCall
from jobs import page_text
from jobs.models import Job

# What a try-on idea's story_shape holds on a saved card.
TRY_ON = "try-on"
# How the Producer names it in the idea's kind: today's words, and those of older chats.
_KINDS = ("clothes-ad", TRY_ON)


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
    """The saved idea, its story_shape set to TRY_ON when the Producer wrote it as the clothes ad.
    The Producer's form is the same for every product, so it says so in `kind`."""
    kind = str(idea.get("kind", "")).strip().casefold().replace(" ", "-")
    if kind.startswith(_KINDS) and sells_clothes(session):
        idea["story_shape"] = TRY_ON
    return idea


def is_try_on(idea: dict[str, Any] | None) -> bool:
    return idea is not None and idea.get("story_shape") == TRY_ON


def makes_try_on(job: Job) -> bool:
    """Whether the idea this ad is made from is the clothes ad."""
    return is_try_on((job.chosen_plan or {}).get("idea"))
