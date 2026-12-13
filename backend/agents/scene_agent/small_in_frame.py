"""A tiny product small in its starting picture (spec #1623, #1630). The picture check keeps
the main part's measured height and the picture's on the ruling (`picture_check.enlarged`).
Under SMALL_IN_FRAME of the height, the Producer is told the size and the video fact with the
picture, and `film` refuses a clip of it with no pinned last frame (ADR 0033)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from agents.scene_prompts import PUSH_IN, ClipMove
from jobs.models import Job
from jobs.tiny_product import VIDEO_FACT, job_is_tiny

from .picture_check import PICTURE_HEIGHT, PRODUCT_HEIGHT

# One 9 mm product in filmed ads (spec #1623): 36 to 73 px tall in a 1920 px frame (1.9% to
# 3.8%) thinned and flattened by about 3 s; 82 px (4.3%) and up held. A starting number from
# one product, not a proof.
SMALL_IN_FRAME = 0.045

HOW_TO_PIN = (
    "To pin it, film with end_picture, or with show_close_frame, its close_frame and a push in."
)


@dataclass(frozen=True)
class Small:
    """The main part's measured height and the picture's, in pixels."""

    product: int
    picture: int

    @property
    def passes(self) -> int:
        """The fewest pixels tall the main part needs in this picture to film unpinned."""
        return math.ceil(self.picture * SMALL_IN_FRAME)

    def told(self) -> str:
        # Floored to a tenth of a percent, so a height under the line never reads as 4.5%.
        share = f"{math.floor(self.product * 1000 / self.picture) / 10:g}%"
        return (
            f"The product's main part is about {self.product} px tall here ({share} of the "
            "picture's height)."
        )


def measured(ruling: Mapping[str, object] | None) -> Small | None:
    """The measurement on a picture's ruling when the product is small in the frame; None when
    it isn't, or nothing was measured."""
    product = (ruling or {}).get(PRODUCT_HEIGHT)
    picture = (ruling or {}).get(PICTURE_HEIGHT)
    if not isinstance(product, int) or not isinstance(picture, int):
        return None
    if product <= 0 or picture <= 0 or product / picture >= SMALL_IN_FRAME:
        return None
    return Small(product, picture)


def of_tiny(job: Job, ruling: dict[str, object] | None) -> Small | None:
    """`measured`, for a tiny product only."""
    small = measured(ruling)
    if small is None:
        return None
    return small if job_is_tiny(job) else None


def pinned(move: ClipMove, has_end_picture: bool) -> bool:
    """Whether the clip ends on a close picture: an end picture, or a push in to a close frame.
    A pull back ends on the wide starting picture, so it is not pinned here."""
    return has_end_picture or move == PUSH_IN


def line(job: Job, ruling: dict[str, object] | None) -> str:
    """What the starting picture's answer adds when its tiny product is small in the frame."""
    small = of_tiny(job, ruling)
    if small is None:
        return ""
    return f" {small.told()} {VIDEO_FACT} {HOW_TO_PIN}"


def refusal(small: Small) -> str:
    """The answer to a film call refused for a tiny product small in its starting picture."""
    return (
        f"Not filmed, nothing was charged. {small.told()} {VIDEO_FACT} Film it one of two ways: "
        "draw a starting picture with the product's main part at least "
        f"{small.passes} px tall in the frame, or pin the last frame to a close picture of the "
        "product (end_picture, or show_close_frame with its close_frame and a push in) with the "
        "action kept small."
    )
