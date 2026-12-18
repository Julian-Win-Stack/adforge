"""Whether a real picture shows the whole product or cuts it off (spec #1806 Piece 13;
prototype).

Julian's rule, Dec 17 2026: when the picture model paints around a photo, the product is never
cut off. A picture that cuts the product off has one use: as it is, with the clip zooming in.

One small vision call per real picture answers which of its edges the product runs out of and
whether the whole product is inside it with background on every side. It is paid once per job
(`pay_once`) and asked the first time code reads the picture's mark. Unsure, failed or refused
counts as cut off.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import (
    BlockedBySafetyFilter,
    Handoff,
    Image,
    ModelRequestFailed,
    UnusableReply,
)

from . import notices
from .library import LibraryEntry
from .models import Job
from .threads import page_photo_answers

logger = logging.getLogger(__name__)

PURPOSE = "mark_product_edges"
EDGES = ("top", "bottom", "left", "right")
type Edge = Literal["top", "bottom", "left", "right"]

# The by-hand question of Dec 17 2026 (27 photos of one shop: 5 whole, 22 cut off, no wrong
# mark by eye), word for word in its two fields.
INSTRUCTIONS = """You are shown one photo of a shop's product. The product is named in \
product_name. Answer two questions about the product itself.
edges_cut: the list of the photo's edges ("top", "bottom", "left", "right") where the product \
itself runs out of the photo, so part of it is outside the picture. People, furniture or the \
room running out of the photo do not count. Empty list if the product does not touch any edge.
whole_product: true only when the whole product is inside the photo and some background shows \
between the product and every edge of the photo. When you are not sure, answer false."""

# The list's fact, once (spec #1806 Round 3 changes, approved in meaning).
LIST_FACT = (
    "The picture model paints around a real picture only when it shows the whole product: "
    "beside an edge where the product leaves the picture it would have to make the product up. "
    "A picture that cuts the product off can start a shot only as it is (use_shop_photo with "
    "crop), filmed as a push in."
)


class _HandOff(Handoff):
    product_name: str


class _Answer(BaseModel):
    edges_cut: list[Edge] = Field(
        description="The photo's edges where the product itself runs out of the photo."
    )
    whole_product: bool = Field(
        description="True only when the whole product is inside the photo with background "
        "between it and every edge."
    )


@dataclass(frozen=True)
class Mark:
    """A real picture's mark: the edges the product runs out of, and whether it is whole."""

    edges_cut: tuple[str, ...]
    whole: bool
    answered: bool = True

    @property
    def cut_off(self) -> bool:
        return not self.whole

    def edges_text(self) -> str:
        return ", ".join(self.edges_cut)

    def line(self) -> str:
        """What a list line says about it."""
        if self.whole:
            return "Shows the whole product."
        if not self.answered:
            return (
                "Not checked for whether it shows the whole product, so treated as cutting it off."
            )
        if self.edges_cut:
            return f"Cuts the product off ({self.edges_text()})."
        return "Cuts the product off."

    def why(self) -> str:
        """The cut, in a refusal's or answer's words."""
        if not self.answered:
            return "it was not checked for whether it shows the whole product"
        if self.edges_cut:
            return f"it cuts the product off ({self.edges_text()})"
        return "it does not show the whole product with room on every side"


UNKNOWN = Mark((), False, answered=False)


def mark(job: Job, item: LibraryEntry) -> Mark:
    """`item`'s mark, asked once per job; a failed or refused call counts as cut off."""
    try:
        answer = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=_HandOff(product_name=job.product.product_name or "the product"),
            output=_Answer,
            images=[Image("Photo", item.file)],
            pay_once=True,
        )
    except (
        UnusableReply,
        OutsideServiceDown,
        UnreadableImage,
        BlockedBySafetyFilter,
        ModelRequestFailed,
    ) as error:
        logger.warning(
            "Job %s: library item %s's edge mark failed (%s)", job.pk, item.number, error
        )
        notices.post_notice(
            job,
            notices.PRODUCT_EDGES_NOT_MARKED,
            f"Library item {item.number} wasn't checked for whether it shows the whole product "
            f"({error}), so it counts as cutting the product off.",
            Message.Level.PROBLEM,
        )
        return UNKNOWN
    edges = tuple(edge for edge in EDGES if edge in answer.edges_cut)
    return Mark(edges, answer.whole_product and not edges)


def marks(job: Job, items: Sequence[LibraryEntry]) -> dict[int, Mark]:
    """Each item's mark by library number, asked together."""
    with page_photo_answers(lambda item: mark(job, item), list(items)) as answers:
        return {item.number: each for item, each in zip(items, answers, strict=True)}
