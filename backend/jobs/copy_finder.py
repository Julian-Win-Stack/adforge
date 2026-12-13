"""The copy finder (spec #1640 part 3.8): the box of the picture model's copy of the product in a
drawing, found by a vision call from the shop photo the product was pasted from.

The picture model can draw its copy of a pasted product at another size and far from where it
was laid (a cross at 0.2 of its laid size 230 px away, a pendant at 1.3 and 250 px away), where
neither matching points nor the outline search find it. The paste steps ask for this box only
when those cheaper searches found nothing, or for the stand-in paste; it is paid once for the
same photo and drawing, so a second use costs nothing.

It sits beside the two other box finders: `jobs.product_guides` (the main part in a shop photo)
and `agents.scene_agent.product_redraw.find` (a drawn product)."""

from gateway.gateway import call_model
from gateway.types import Handoff, Image

from . import product_card
from .models import Job
from .product_look import Box, Found

PURPOSE = "find_copy_in_drawing"
# A box narrower or shorter than this share of the drawing is no copy.
SMALLEST_SHARE = 0.002

INSTRUCTIONS = """Image 1 is the shop's photo of the product named in the handoff. Image 2 is a
picture with a copy of that product drawn into it, maybe at another size, place or turn, and
maybe small. Find the copy in Image 2. Give a tight box around its main part only: the part that
carries its shape (such as a pendant, a charm or the head of a tool), leaving out any chain, cord
or strap that leads to it. Give it as shares of Image 2's width and height, 0 to 1 (left, top,
right, bottom). If no copy of the product is in Image 2, give a box of zero size."""


class _Handoff(Handoff):
    product_name: str


def find_copy(job: Job, photo_key: str, drawing_key: str) -> Box | None:
    """The box, as shares of the drawing at `drawing_key`, of the main part of the product's
    copy the picture model drew there, from the shop photo at `photo_key`; None when it isn't
    there. Raises when the call fails: the caller says why."""
    box = call_model(
        job=job,
        purpose=PURPOSE,
        instructions=INSTRUCTIONS,
        handoff=_Handoff(product_name=product_card.card_of(job).name),
        output=Found,
        images=[Image("Image 1", photo_key), Image("Image 2", drawing_key)],
        pay_once=True,
    ).box
    left, right = sorted((_share(box.left), _share(box.right)))
    top, bottom = sorted((_share(box.top), _share(box.bottom)))
    if right - left < SMALLEST_SHARE or bottom - top < SMALLEST_SHARE:
        return None
    return Box(left=left, top=top, right=right, bottom=bottom)


def _share(value: float) -> float:
    return min(max(value, 0.0), 1.0)
