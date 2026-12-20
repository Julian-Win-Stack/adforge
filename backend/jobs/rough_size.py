"""PROTOTYPE of ticket #1942 (spec #1933), never merged: steps 4 and 5 of the product's size
read, after the page, the listing and the worn photos gave nothing.

Step 4 measures a rough size against a person standing beside the product or an everyday thing
with a usual size, kept from `beside`. Step 5 guesses a size from the name and page text, kept
apart in `Product.longest_side_guess_mm`: never a size, only the owner's size question."""

import io
import logging
from collections.abc import Sequence
from statistics import median
from typing import Literal

import PIL.Image
from django.conf import settings
from django.db import transaction
from pydantic import BaseModel, FiniteFloat

from adforge import file_store
from gateway.gateway import call_model, charged_to
from gateway.types import Handoff, Image

from . import body_measure, notices, product_card, tiny_product
from .library import LibraryEntry
from .models import Job, Product

logger = logging.getLogger(__name__)

BESIDE_PURPOSE = "measure_beside_product"
GUESS_PURPOSE = "guess_product_size"
FROM_BESIDE = tiny_product.FROM_BESIDE
MOST_BESIDE_PHOTOS = 8

BESIDE_INSTRUCTIONS = f"""The picture shows the product named in the handoff. Nobody needs to
wear or hold it. Find one ruler beside the product to read its size against:
- a person standing or sitting beside it: give the same body points as below for that person; or
- an everyday thing with a usual size (a door, a chair, a table, a sofa, a laptop, a book, a mug,
  a phone): name the thing, its usual length in centimetres, and the two ends of that length in
  the picture.
A thing with no usual size (a plant, a vase, a rock, a box) is never a ruler: say ruler "none".
The ruler counts only when it is about as far from the camera as the product; say so in
same_distance. Prefer a person over a thing.

Give points as whole numbers from 0 to 1000: x across the picture's width (0 left edge, 1000
right edge), y down its height (0 top, 1000 bottom). Be as exact as you can.

For a person, give each part's two points whenever it shows (leave it out when hidden, turned
away or cut off):
- pupils: the centres of the left and right pupil, only when the face looks toward the camera.
- neck: the neck's left and right skin outline at its narrowest.
- knuckles: the outer edge at the index finger's knuckle and at the little finger's knuckle.
- face: the face's outline at the cheekbones, only when the face looks toward the camera.
Say whether that person is an adult or a child.

Give a tight box around the product's main part (leaving out a chain, cord or strap), in the
same 0-1000 numbers. {body_measure.BOX_PRODUCT_ITSELF}

Then say whether the product's real longest side can be read off this picture: yes only when
its whole main part is inside the picture with nothing hiding the ends of its longest side, its
longest side lies roughly flat to the camera, and it keeps its own shape. Give a short reason
either way."""

GUESS_INSTRUCTIONS = "Estimate the main part's longest side in mm, one number."

NO_RULER = "no ruler beside the product"
NOT_SAME_DISTANCE = "the ruler is not as far from the camera as the product"
NO_THING_SIZE = "the thing named as the ruler has no usable size"


class BesideMeasured(BaseModel):
    ruler: Literal["person", "thing", "none"]
    person: Literal["adult", "child", "none"]
    pupils: body_measure.Pair | None
    neck: body_measure.Pair | None
    knuckles: body_measure.Pair | None
    face: body_measure.Pair | None
    thing_name: str
    thing_usual_cm: FiniteFloat | None
    thing_ends: body_measure.Pair | None
    same_distance: bool
    product_box: body_measure.Box | None
    longest_side_readable: bool
    readable_why: str


class _BesideHandoff(Handoff):
    product_name: str


class Guess(BaseModel):
    mm: FiniteFloat | None


class _GuessHandoff(Handoff):
    product_name: str
    page_text: str
    buyer_picked_sizes_mm: list[float]


def per_cm_of(measured: BesideMeasured, width: int, height: int) -> float | str:
    """Pixels per centimetre at the product from the ruler, or why there is none."""
    if measured.ruler == "none":
        return NO_RULER
    if not measured.same_distance:
        return NOT_SAME_DISTANCE
    if not measured.longest_side_readable:
        return (
            f"the product's longest side can't be read off this picture ({measured.readable_why})"
        )
    if measured.ruler == "person":
        scale = body_measure.scale_of(
            body_measure.Measured(
                person=measured.person,
                product_on="body",
                product_box=measured.product_box,
                longest_side_readable=True,
                readable_why="",
                pupils=measured.pupils,
                neck=measured.neck,
                knuckles=measured.knuckles,
                fingertip=None,
                face=measured.face,
            ),
            width,
            height,
        )
        return scale if isinstance(scale, str) else scale.per_cm
    ends, usual = measured.thing_ends, measured.thing_usual_cm
    if ends is None or not usual or usual <= 0:
        return NO_THING_SIZE
    across = (ends.first.x - ends.second.x) / 1000 * width
    down = (ends.first.y - ends.second.y) / 1000 * height
    px = float((across * across + down * down) ** 0.5)
    if px < body_measure.LEAST_PART_PX:
        return NO_THING_SIZE
    return px / usual


def _measure(job: Job, key: str) -> BesideMeasured:
    return call_model(
        job=job,
        purpose=BESIDE_PURPOSE,
        instructions=BESIDE_INSTRUCTIONS,
        handoff=_BesideHandoff(product_name=product_card.card_of(job).name),
        output=BesideMeasured,
        images=[Image("The picture", key)],
        pay_once=True,
    )


def size_beside(
    job: Job, photos: Sequence[LibraryEntry], first: Sequence[int]
) -> tuple[float, list[dict[str, object]]] | None:
    """The rough longest side in mm against a ruler beside the product: the photos numbered in
    `first` (those step 3 measured) and then the other real photos, at most MOST_BESIDE_PHOTOS
    calls, the median over the photos that gave one. Never raises."""
    order = {number: at for at, number in enumerate(first)}
    tried = sorted(
        (item for item in photos if item.kind != "chart"),
        key=lambda item: (item.number not in order, order.get(item.number, 0), item.number),
    )[:MOST_BESIDE_PHOTOS]
    found: list[float] = []
    record: list[dict[str, object]] = []
    for item in tried:
        try:
            with PIL.Image.open(io.BytesIO(file_store.read(item.file))) as opened:
                width, height = opened.size
            measured = _measure(job, item.file)
        except Exception as error:  # A measurement never stops the look line.
            logger.warning("Job %s: photo %s beside measure failed: %s", job.pk, item.number, error)
            notices.post_once(
                Product.objects.get(pk=job.product_id),
                notices.SIZE_BESIDE_FAILED,
                f"Measuring the product against a ruler beside it in the shop's photo "
                f"{item.number} failed ({type(error).__name__}: {error}); the photo is skipped.",
            )
            record.append(
                {"photo": item.number, "measure": f"the measure failed ({type(error).__name__})"}
            )
            continue
        box = measured.product_box
        per_cm = body_measure.NO_PRODUCT if box is None else per_cm_of(measured, width, height)
        if isinstance(per_cm, str) or box is None:
            record.append({"photo": item.number, "ruler": measured.ruler, "measure": per_cm})
            continue
        product_px = max(
            abs(box.right - box.left) / 1000 * width, abs(box.bottom - box.top) / 1000 * height
        )
        mm = product_px / per_cm * 10
        found.append(mm)
        record.append(
            {
                "photo": item.number,
                "ruler": measured.thing_name if measured.ruler == "thing" else measured.person,
                "px_per_cm": round(per_cm, 2),
                "product_px": round(product_px, 1),
                "mm": round(mm, 1),
            }
        )
    if not found:
        return None
    return round(float(median(found)), 1), record


def keep_beside(job: Job, photos: Sequence[LibraryEntry]) -> bool:
    """Step 4: keep a rough size from `beside` when no size is kept yet. True when a size is
    kept (now or before)."""
    product = Product.objects.get(pk=job.product_id)
    if product.longest_side_mm is not None:
        return True
    if not settings.SIZE_BESIDE_PHOTOS:
        return False
    # The photos step 3 measured come first, in its order (`body_measure.size_from_photos`).
    first = [
        item.number
        for item in sorted(
            (
                item
                for item in photos
                if item.person in ("hands only", "body")
                or (item.person == "" and item.alone != "yes" and item.kind != "chart")
            ),
            key=lambda item: (body_measure._PERSON_ORDER[item.person], item.number),
        )[: body_measure.MOST_SIZE_PHOTOS]
    ]
    with charged_to(None):
        read = size_beside(job, photos, first)
    if read is None:
        return False
    mm, record = read
    with transaction.atomic():
        kept = Product.objects.select_for_update().get(pk=job.product_id)
        if kept.longest_side_mm is not None:
            return True
        kept.longest_side_mm = mm
        kept.longest_side_from = FROM_BESIDE
        kept.longest_side_photos = [*kept.longest_side_photos, *record]
        kept.save(update_fields=["longest_side_mm", "longest_side_from", "longest_side_photos"])
    return True


def keep_guess(job: Job) -> None:
    """Step 5: with no size from any step, keep a text guess apart in `longest_side_guess_mm`, once.
    Never a size: nothing that reads `longest_side_mm` sees it. Never raises."""
    product = Product.objects.get(pk=job.product_id)
    if (
        product.longest_side_mm is not None
        or product.longest_side_guess_mm is not None
        or not settings.SIZE_GUESS
    ):
        return
    try:
        with charged_to(None):
            guess = call_model(
                job=job,
                purpose=GUESS_PURPOSE,
                instructions=GUESS_INSTRUCTIONS,
                handoff=_GuessHandoff(
                    product_name=product.product_name or product_card.card_of(job).name,
                    page_text=product.page_text_full or product.page_text,
                    buyer_picked_sizes_mm=list(product.longest_side_range_mm or []),
                ),
                output=Guess,
                pay_once=True,
            )
    except Exception as error:
        logger.warning("Job %s: the size guess failed: %s", job.pk, error)
        notices.post_once(
            product,
            notices.SIZE_GUESS_FAILED,
            f"Guessing the product's size from its text failed ({type(error).__name__}: "
            f"{error}); the owner's size question goes without a pick.",
        )
        return
    if guess.mm is None or guess.mm <= 0:
        return
    Product.objects.filter(pk=product.pk, longest_side_guess_mm__isnull=True).update(
        longest_side_guess_mm=round(guess.mm, 1)
    )
