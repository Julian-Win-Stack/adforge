"""A tiny product small in its starting picture (spec #1623, #1630), and a starting picture
holding the shop's real product (#1646). The picture check keeps a tiny product's measured
height and the picture's on the ruling (`picture_check.enlarged`). Under SMALL_IN_FRAME of the
height, the Producer is told the size and the video fact with the picture, and `film` refuses a
clip of it with no pinned last frame (ADR 0033). A picture whose ruling has `real_product` is
told and refused the same way whatever the product's size, with its own fact."""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass

from agents.scene_prompts import PUSH_IN, ClipMove
from chat.models import Message
from jobs import notices, product_guides
from jobs.models import Job
from jobs.tiny_product import VIDEO_FACT, job_is_tiny

from . import product_redraw
from .picture_check import PICTURE_HEIGHT, PRODUCT_HEIGHT, REAL_PRODUCT

logger = logging.getLogger(__name__)

# One 9 mm product in filmed ads (spec #1623): 36 to 73 px tall in a 1920 px frame (1.9% to
# 3.8%) thinned and flattened by about 3 s; 82 px (4.3%) and up held. A starting number from
# one product, not a proof.
SMALL_IN_FRAME = 0.045

HOW_TO_PIN = (
    "To pin it, film with end_picture, or with show_close_frame, its close_frame and a push in."
)

# Measured on the real-product prototype (spec #1640 part 9): unpinned clips from a starting
# picture holding the shop's real product kept it in 0 of 2; clips pinned to a close last frame
# made from it kept it in 6 of 6, then 8 of 10. Word for word from the spec.
REAL_PRODUCT_FILM_FACT = (
    "This picture holds the shop's real product. The video model redraws the product's small "
    "parts within a second unless the clip's last frame is pinned to a close picture made from "
    "the real product, so film it pinned: with end_picture, or with show_close_frame, its "
    "close_frame and a push in, the action kept small."
)
REAL_PRODUCT_REFUSAL = f"Not filmed, nothing was charged. {REAL_PRODUCT_FILM_FACT}"
# Prototype paste-by-default (Julian Dec 13 8:14 PM PT): the real-product film refusal is gone
# while settings.BIG_REAL_FILMS_FREE is on; told as model facts instead. The turning fact is
# from the Dec 13 film test (tin and brush turned in the clip: the video model invented sides
# and states no photo shows, pinned or not; a box moved without turning kept its print).
# Dec 13 film tests (takeover/no-turn, Julian's "ok" 8:45 PM PT): told at the film step.
TURNING_FACT = (
    "Measured with the video model on pictures holding the shop's real product: a product that "
    "moves in the clip keeps its look when the clip also lands on an end picture holding the "
    "real product (make_end_picture pastes it back), facing the camera the same way as at the "
    "start: 0.7 to 1.4 px off in every frame measured. Words alone don't hold it: the same "
    "start with 'the label stays facing the camera' and no end picture turned the product away "
    "within 3 s. Time the move doesn't need gets a made-up move even with both pictures real "
    "(a brush flipped over in a 4 s clip and stayed flat in 3 s), so a clip no longer than the "
    "move between the two pictures needs holds best."
)
REFILM_FACT = (
    "The same film request gives the same clip (3 of 3 identical), so filming again unchanged "
    "gives the same result; a change in the length, the end picture or the move gives a new one."
)
SMALL_REAL_PRODUCT_FACT = (
    "This picture holds the shop's real product, small in the frame. The video model redraws "
    "a small product's small parts within a second unless the clip's last frame is pinned to a "
    "close picture made from the real product (end_picture, or show_close_frame with a push in): "
    "pinned, a still real product held in 14 of 16 clips; unpinned, a small pendant in 0 of 2."
)


def settings_films_free() -> bool:
    """Whether the real-product film refusal is off (the prototype's switch)."""
    from django.conf import settings

    return bool(settings.BIG_REAL_FILMS_FREE)


def big_real_films_free(ruling: Mapping[str, object] | None) -> bool:
    """Whether a picture holding the real product films unpinned: the switch is on and the
    product's main part is at least SMALL_IN_FRAME of the picture's height."""
    from django.conf import settings

    if not settings.BIG_REAL_FILMS_FREE or not holds_real_product(ruling):
        return False
    product = (ruling or {}).get(PRODUCT_HEIGHT)
    picture = (ruling or {}).get(PICTURE_HEIGHT)
    if not isinstance(product, int) or not isinstance(picture, int) or picture <= 0:
        return False
    return product / picture >= SMALL_IN_FRAME


# What the drawn-product finder is told it is looking for in a fitted shop photo.
SEARCHING_REAL_PRODUCT = "the shop's real product in a fitted shop photo"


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


def holds_real_product(ruling: Mapping[str, object] | None) -> bool:
    """Whether code marked the picture as holding the shop's real product."""
    return (ruling or {}).get(REAL_PRODUCT) is True


def measured_real_product(job: Job, picture: str, photo: str, scene: int) -> dict[str, object]:
    """The ruling keys for scene `scene`'s starting picture fitted from the shop photo `photo`:
    the real product's mark and its main part's height, found by the drawn-product finder (paid
    once). Empty when it is not found, or the finder fails (with a notice); never raises but on
    a pause."""
    # Imported here: agents.pause imports the drawing modules that call this one.
    from agents.pause import StoppedByPause

    try:
        box = product_redraw.find(job, picture, [photo], SEARCHING_REAL_PRODUCT)
        if box is None:
            return {}
        height = product_guides.open_picture(picture).size[1]
    except StoppedByPause:
        raise
    except Exception as error:
        logger.warning("Real product not measured in %s: %s", picture, error)
        notices.post_notice(
            job,
            notices.REAL_PRODUCT_NOT_MEASURED,
            f"Scene {scene}'s fitted shop photo wasn't measured for the real product, so it is "
            f"not refused an unpinned clip: {error}.",
            Message.Level.PROBLEM,
            scene=scene,
        )
        return {}
    return {
        REAL_PRODUCT: True,
        PRODUCT_HEIGHT: round((box.bottom - box.top) * height),
        PICTURE_HEIGHT: height,
    }


def line(job: Job, ruling: dict[str, object] | None) -> str:
    """What the starting picture's answer adds when it holds the shop's real product, else when
    its tiny product is small in the frame."""
    if big_real_films_free(ruling):
        return f" {TURNING_FACT}"
    if holds_real_product(ruling):
        if settings_films_free():
            return f" {SMALL_REAL_PRODUCT_FACT} {TURNING_FACT}"
        return f" {REAL_PRODUCT_FILM_FACT}"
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
