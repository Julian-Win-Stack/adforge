"""Ask the owner the product's size on the Ideas card (spec #1933 ticket #1943, PROTOTYPE).

When the size read is finished and found no real size (only a rough size measured beside a
person or a thing, or no size and a guess from the text), the Producer is told, as a changing
fact before its turn, to ask the owner as one question with the guess as its pick. The owner's
answer reaches write_plan's owner_size_mm box and is kept as the product's real size from
`owner`, winning over every other step and kept for later ads. Nothing waits for the owner.
Off with OWNER_SIZE_ASK=0 (the fact is not told; a size written in the box is still kept)."""

import os
from uuid import UUID

from django.db import transaction

from . import tiny_product
from .models import PlanCard, Product

# `Product.longest_side_from` for a size the owner gave (ticket #1943).
FROM_OWNER = "owner"
# The size read's state once finished (jobs.product_look.SIZE_DONE).
SIZE_DONE = "done"

ASK_FACT = (
    "No real size was found for this product on the page, in the listing or in the photos. "
    "The app's guess is about {size} at its longest, rough. Ask the owner on this card, as one "
    "question with the guess as your pick. Leave the question out for a soft product that "
    "takes its size from the body wearing it, such as clothing."
)

OWNER_SIZE_BOX = (
    "The product's longest side in millimetres, as the owner gave it in answer to a size "
    "question on the Ideas card (a tap on your guess counts). The app keeps it as the "
    "product's real size for this ad and its later ads. Leave it null when the owner gave none."
)


def on() -> bool:
    return os.environ.get("OWNER_SIZE_ASK", "1") != "0"


def plain(mm: float) -> str:
    """A size as it reads plainly: 20 mm, 45 cm, 2.1 m."""
    if mm < 100:
        return f"{mm:.0f} mm"
    if mm < 1000:
        return f"{mm / 10:.0f} cm"
    return f"{mm / 1000:.1f} m".replace(".0 m", " m")


def asked_size(product: Product) -> float | None:
    """The rough or guessed size the owner is asked about; None when there is nothing to ask:
    the read is unfinished, the size is real, or the owner already gave one."""
    if product.longest_side_status != SIZE_DONE or product.longest_side_from == FROM_OWNER:
        return None
    if product.longest_side_mm is not None:
        return (
            product.longest_side_mm
            if product.longest_side_from == tiny_product.FROM_BESIDE
            else None
        )
    guess = product.longest_side_guess_mm
    return guess if guess else None


def card_can_ask(product: Product) -> bool:
    """Whether an Ideas card can still carry the question: the chat's latest card is not
    answered yet, or none was shown. Once the owner answered it, nothing is asked."""
    if (session_id := product.session_id) is None:
        return True
    latest = PlanCard.objects.filter(session_id=session_id).order_by("-created_at").first()
    return latest is None or latest.answered_at is None


def ask_fact(product: Product) -> str:
    """The fact the Producer reads before it writes the Ideas card, or nothing."""
    if not on() or not card_can_ask(product) or (size := asked_size(product)) is None:
        return ""
    return ASK_FACT.format(size=plain(size))


def keep_owner_size(product_id: UUID, mm: float | None) -> bool:
    """Keep a size the owner gave as the product's real size from `owner`. A blank or
    non-positive box keeps nothing. Whether it was kept."""
    if mm is None or mm <= 0:
        return False
    with transaction.atomic():
        kept = Product.objects.select_for_update().get(pk=product_id)
        kept.longest_side_mm = round(float(mm), 1)
        kept.longest_side_from = FROM_OWNER
        kept.longest_side_photos = [{"owner": round(float(mm), 1)}]
        kept.save(update_fields=["longest_side_mm", "longest_side_from", "longest_side_photos"])
    return True
