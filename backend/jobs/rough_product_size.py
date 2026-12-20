"""Measure a product against a nearby ruler or keep a separate guess from its text."""

import logging
import math
from collections.abc import Sequence
from statistics import median
from typing import Annotated, Literal

import PIL.Image
from django.conf import settings
from pydantic import BaseModel, Field, FiniteFloat

from adforge import file_store
from gateway.gateway import call_model
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import body_measure, notices, page, product_card
from .library import LibraryEntry
from .models import Job, Product

logger = logging.getLogger(__name__)

BESIDE_PURPOSE = "measure_product_beside"
GUESS_PURPOSE = "guess_product_size"
MOST_BESIDE_PHOTOS = 8

BESIDE_INSTRUCTIONS = f"""Measure the named product against a person standing beside it or
an everyday thing beside it, such as a door, chair, table, sofa, laptop, book, mug or phone.
Use a reference only when it is about as far from the camera as the product. Choose one ruler:
a person, an everyday thing with a usual size, or none. A plant, vase or rock has no usual size.
For a person, give their age group and the body-part points below. Set product_on to none.
For a thing, give its name, whether it has a usual size, and the length in centimetres of a
usual dimension lying flat to the camera, with the two endpoints of that dimension in the photo.
Box the product's main part itself, leaving out chains, cords, straps and packaging.
Its longest side is readable only when the whole main part is in the photo, the longest side
lies roughly flat to the camera and the product keeps its own shape. Give a short reason either
way. Give all picture points and the box in whole numbers from 0 to 1000 across and down the image.

{body_measure.BODY_POINTS}"""

GUESS_INSTRUCTIONS = "Estimate the main part's longest side in mm, one number."
PHOTO_LABEL = "The shop's photo"


class _ProductName(Handoff):
    product_name: str


class _GuessInput(_ProductName):
    product_url: str
    page_text: str
    buyer_sizes_mm: list[float]


_PositiveLength = Annotated[FiniteFloat, Field(gt=0)]


class _Guess(BaseModel):
    longest_side_mm: _PositiveLength | None


class _Thing(BaseModel):
    name: str
    has_usual_size: bool
    usual_cm: _PositiveLength | None
    ends: body_measure.Pair | None


class _Beside(body_measure.Measured):
    ruler: Literal["person", "thing", "none"]
    same_distance: bool
    thing: _Thing | None


def size_from_photos(
    job: Job, photos: Sequence[LibraryEntry]
) -> tuple[float, list[dict[str, object]]] | None:
    """Try the worn and held candidates first, then the other shop photos."""
    from agents.pause import StoppedByPause

    if not settings.ROUGH_PRODUCT_SIZE:
        return None
    worn = body_measure.photos_for_size(photos)
    tried = {photo.number for photo in worn}
    candidates = [*worn, *(p for p in photos if p.number not in tried and p.kind != "chart")]
    product = Product.objects.get(pk=job.product_id)
    handoff = _ProductName(product_name=product_card.card_of(job).name)
    found: list[float] = []
    record: list[dict[str, object]] = []
    for photo in candidates[:MOST_BESIDE_PHOTOS]:
        try:
            with file_store.opened(photo.file) as stored, PIL.Image.open(stored) as picture:
                width, height = picture.size
            answer = _ask_once(
                job,
                purpose=BESIDE_PURPOSE,
                instructions=BESIDE_INSTRUCTIONS,
                handoff=handoff,
                images=[Image(PHOTO_LABEL, photo.file)],
                output=_Beside,
            )
            measured = _measure(answer, width, height)
        except StoppedByPause:
            raise
        except Exception as error:
            logger.warning(
                "Product %s: photo %s beside measure failed: %s", product.pk, photo.number, error
            )
            notices.post_once(
                product,
                notices.BESIDE_SIZE_FAILED,
                f"Measuring the size beside the product in photo {photo.number} failed "
                f"({type(error).__name__}: {error}); that photo is skipped.",
            )
            measured = f"the measure failed ({type(error).__name__})"
        if isinstance(measured, str):
            record.append({"photo": photo.number, "measure": measured})
        else:
            mm, details = measured
            record.append({"photo": photo.number, **details, "mm": round(mm, 1)})
            found.append(mm)
    mm = round(float(median(found)), 1) if found else 0
    return (mm, record) if mm > 0 else None


def _measure(answer: _Beside, width: int, height: int) -> tuple[float, dict[str, object]] | str:
    if answer.ruler == "none":
        return "no ruler beside the product"
    if not answer.same_distance:
        return "the ruler and product are different distances from the camera"
    box = answer.product_box
    if box is None:
        return body_measure.NO_PRODUCT
    if not (0 <= box.left < box.right <= 1000 and 0 <= box.top < box.bottom <= 1000):
        return "the product's box is unordered or extends outside the photo"
    if why := body_measure.unreadable(answer):
        return why
    if answer.ruler == "person":
        for part in body_measure.PARTS:
            pair = getattr(answer, part)
            if pair is not None and not _inside_photo(pair):
                return "the ruler's endpoints extend outside the photo"
        scale = body_measure.scale_of(answer, width, height)
        if isinstance(scale, str):
            return scale
        per_cm = scale.per_cm
        details: dict[str, object] = {"ruler": "person", **scale.form()}
    else:
        thing = answer.thing
        if (
            thing is None
            or not thing.has_usual_size
            or thing.usual_cm is None
            or thing.ends is None
        ):
            return "no everyday thing with a usual size was measured"
        ends = thing.ends
        if not _inside_photo(ends):
            return "the ruler's endpoints extend outside the photo"
        across = (ends.first.x - ends.second.x) / 1000 * width
        down = (ends.first.y - ends.second.y) / 1000 * height
        pixels = math.hypot(across, down)
        if pixels < body_measure.LEAST_PART_PX:
            return "the ruler is too small to measure"
        per_cm = pixels / thing.usual_cm
        details = {"ruler": thing.name, "usual_cm": thing.usual_cm, "px_per_cm": round(per_cm, 2)}
    product_px = max((box.right - box.left) / 1000 * width, (box.bottom - box.top) / 1000 * height)
    mm = product_px / per_cm * 10
    if not math.isfinite(mm) or mm <= 0:
        return "the product's box gives no size"
    return mm, {**details, "product_px": round(product_px, 1)}


def _inside_photo(pair: body_measure.Pair) -> bool:
    return all(
        0 <= number <= 1000 for point in (pair.first, pair.second) for number in (point.x, point.y)
    )


def keep_guess(job: Job, product: Product) -> None:
    """Keep only the text guess. Real dimensions are saved and used independently."""
    from agents.pause import StoppedByPause

    if not settings.PRODUCT_SIZE_GUESS:
        return
    if product.longest_side_mm is not None or product.longest_side_guess_mm is not None:
        return
    try:
        guess = _ask_once(
            job,
            purpose=GUESS_PURPOSE,
            instructions=GUESS_INSTRUCTIONS,
            handoff=_GuessInput(
                product_name=product_card.card_of(product).name,
                product_url=product.product_url,
                page_text=page.for_model(product.page_text),
                buyer_sizes_mm=product.longest_side_range_mm,
            ),
            output=_Guess,
        )
    except StoppedByPause:
        raise
    except Exception as error:
        logger.warning("Product %s: text size guess failed: %s", product.pk, error)
        notices.post_once(
            product,
            notices.PRODUCT_SIZE_GUESS_FAILED,
            f"Guessing the product's size from the page text failed ({type(error).__name__}: "
            f"{error}); no guess is kept.",
        )
        return
    if guess.longest_side_mm is None:
        notices.post_once(
            product,
            notices.PRODUCT_SIZE_GUESS_FAILED,
            "The page text gave no answer to the product size guess.",
        )
        return
    Product.objects.filter(
        pk=product.pk,
        page_html_key=product.page_html_key,
        longest_side_mm=None,
        longest_side_guess_mm=None,
    ).update(longest_side_guess_mm=guess.longest_side_mm)


def _ask_once[Answer: BaseModel](
    job: Job,
    *,
    purpose: str,
    instructions: str,
    handoff: Handoff,
    output: type[Answer],
    images: Sequence[Image] = (),
) -> Answer:
    """Recover a recorded attempt for this product even when resumed from another ad."""
    attempts = ModelCall.objects.filter(
        job__product_id=job.product_id,
        purpose=purpose,
        images=[{"label": image.label, "key": image.key} for image in images],
    )
    if isinstance(handoff, _GuessInput):
        attempts = attempts.filter(handoff__product_url=handoff.product_url)
    attempt = attempts.last()
    if attempt is None:
        return call_model(
            job=job,
            purpose=purpose,
            instructions=instructions,
            handoff=handoff,
            output=output,
            images=images,
            single_attempt=True,
            save_intent=True,
        )
    if attempt.outcome == ModelCall.Outcome.SUCCEEDED:
        return output.model_validate(attempt.output)
    raise ValueError(attempt.error or "the worker stopped before the size call answered")
