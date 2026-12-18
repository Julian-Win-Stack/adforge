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
from jobs import notices, product_edges, product_guides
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
# made from it kept it in 6 of 6, then 8 of 10. Prototype fix 7 (Julian, Dec 18): told, not
# refused; the four facts for a shot that can't end on a fixed picture are advice.
REAL_PRODUCT_FILM_FACT = (
    "This picture holds the shop's real product. The video model redraws a product's small "
    "parts within about a second, and a fixed last frame made from the real product holds them "
    "best, so when the shot allows it (a zoom in or out, a slide, a small movement), end on "
    "one: end_picture, or show_close_frame with its close_frame and a push in. When the shot "
    "can't end on a fixed picture (a worn product turning with the body, a big or fast action, "
    "a talking shot), four things help the product last: a short clip, 2 to 4 seconds, because "
    "the redraw grows with every second; the product keeps facing the same way, because a side "
    "the picture doesn't show is made up; nothing passes in front of it, because what comes "
    "back after being covered is redrawn; and the product large in the frame, because the "
    "fewer pixels a part has, the sooner it is redrawn."
)
CUT_EDGES = product_edges.CUT_EDGES
CUT_FILM_FACT = (
    "This picture is a real picture that cuts the product off at the {edges}. The video model "
    "makes up whatever the picture does not hold, so a move that shows past that edge (a pull "
    "back, a pan or tilt toward it, a person stepping back, the product moving so the missing "
    "part comes into view) or an end picture drawn wider shows a made-up part of the product. "
    "Movement that stays inside the picture keeps it as photographed."
)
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


def cut_edges(mark: product_edges.Mark) -> dict[str, object]:
    """Ruling keys for a fitted photo that still cuts off the product."""
    if mark.whole:
        return {}
    return {REAL_PRODUCT: True, CUT_EDGES: list(mark.edges_cut) or ["unknown"]}


def cut_off(ruling: Mapping[str, object] | None) -> bool:
    return bool((ruling or {}).get(CUT_EDGES))


def cut_film_fact(ruling: Mapping[str, object] | None) -> str:
    """What the Producer is told before filming a kept real picture that cuts the product off,
    naming the edges code marked."""
    marked = (ruling or {}).get(CUT_EDGES)
    listed = marked if isinstance(marked, list) else []
    edges = [str(edge) for edge in listed if edge != "unknown"]
    if not edges:
        named = "edge or edges it touches"
    elif len(edges) == 1:
        named = f"{edges[0]} edge"
    else:
        named = f"{', '.join(edges[:-1])} and {edges[-1]} edges"
    return CUT_FILM_FACT.format(edges=named)


def line(job: Job, ruling: dict[str, object] | None) -> str:
    """What the starting picture's answer adds when it holds the shop's real product (and, when
    its tiny product is also small in the frame, the tiny fact, whose refusal still applies),
    else when its tiny product is small in the frame."""
    small = of_tiny(job, ruling)
    tiny = "" if small is None else f" {small.told()} {VIDEO_FACT} {HOW_TO_PIN}"
    if cut_off(ruling):
        return f" {cut_film_fact(ruling)} {REAL_PRODUCT_FILM_FACT}{tiny}"
    if holds_real_product(ruling):
        return f" {REAL_PRODUCT_FILM_FACT}{tiny}"
    return tiny


def refusal(small: Small) -> str:
    """The answer to a film call refused for a tiny product small in its starting picture."""
    return (
        f"Not filmed, nothing was charged. {small.told()} {VIDEO_FACT} Film it one of two ways: "
        "draw a starting picture with the product's main part at least "
        f"{small.passes} px tall in the frame, or pin the last frame to a close picture of the "
        "product (end_picture, or show_close_frame with its close_frame and a push in) with the "
        "action kept small."
    )
