"""A product the picture model drew next to a person, brought to its true size (spec #1640
part 5.8).

The picture model guesses a small product's size next to a person: a 20 mm pendant can come
out the size of a hand. When the product's longest side is known, code measures the person who
wears or holds it, as drawn (`body_measure`), and when the product is drawn too big it resizes
the picture smoothly around it (`true_size.warp_box`), chain, shadow and light with it. A
product drawn too small is left alone and nothing is said. Measured on 66 pictures: tried 16
times, changed the size 3 times, "can't measure" 13 times; one cheap look each, no harm.

Only for pictures the model drew with the product in them: fresh starting pictures and product
shots, never edits, end pictures or pictures holding pasted real pixels."""

import io
import logging
from dataclasses import dataclass

import numpy as np
import PIL.Image

from adforge import file_store

from . import body_measure, notices, tiny_product, true_size
from .models import Job, Product
from .real_photo import save_picture

logger = logging.getLogger(__name__)

# The resized picture's file name.
RESIZED_NAME = "body-sized.png"
# Why a product drawn smaller than its true size is left as drawn, as recorded.
ONLY_SHRUNK = "drawn pictures are only shrunk"
# A product box shorter than this (pixels) is not measured.
LEAST_BOX_PX = 2


@dataclass(frozen=True)
class DrawnSizing:
    """What code did about a drawn product's size next to the person: the picture's file (a
    new one when resized), the line for the Producer ("" when nothing is said) and the record
    kept in the picture's form as `body_size`."""

    file: str
    line: str
    record: dict[str, object]


def product_mm(job: Job) -> float | None:
    """The product's main part's longest side in millimetres, when known (spec part 5.1), read
    from the database: another step may have written it since `job.product` was loaded."""
    mm = Product.objects.only("longest_side_mm").get(pk=job.product_id).longest_side_mm
    return float(mm) if mm is not None and mm > 0 else None


def size_drawn(job: Job, file: str) -> DrawnSizing | None:
    """A drawn picture with the product on or with a person, resized so the product is its true
    size next to that person as drawn. None when nothing is measured: the size is unknown, no
    person wears or holds it, the product isn't found or the measure failed."""
    mm = product_mm(job)
    if mm is None:
        return None
    try:
        measured = body_measure.measure(job, file)
    except Exception as error:  # A measurement never fails a picture.
        logger.warning("Job %s: drawn product's size measure failed: %s", job.pk, error)
        notices.post_once(
            job,
            notices.PERSON_MEASURE_FAILED,
            f"Measuring the person in a drawn picture failed ({type(error).__name__}: {error}); "
            "the picture is kept at the size the model drew.",
        )
        return None
    if measured.person == "none" or measured.product_box is None:
        return None
    with PIL.Image.open(io.BytesIO(file_store.read(file))) as opened:
        picture = opened.convert("RGB")
    width, height = picture.size
    box = measured.product_box
    left, right = sorted((box.left / 1000 * width, box.right / 1000 * width))
    top, bottom = sorted((box.top / 1000 * height, box.bottom / 1000 * height))
    now = max(right - left, bottom - top)
    if now < LEAST_BOX_PX:
        return None
    scale = body_measure.unreadable(measured) or body_measure.scale_of(measured, width, height)
    record: dict[str, object] = {
        "measure": scale if isinstance(scale, str) else scale.form(),
        "product_px": round(now, 1),
    }
    if isinstance(scale, str):
        return DrawnSizing(file, "", record)
    true = mm / 10 * scale.per_cm
    goal = true_size.floored(now, true) / now
    record.update(true_px=round(true, 1), s_asked=round(true / now, 3), s_done=1.0)
    if true_size.near_enough(goal, by_person=True, rough=scale.rough):
        return _sizing_with_source(job, file, true_size.ABOUT_RIGHT, record)
    if goal > 1:
        # A product drawn smaller than its true size is left as drawn, and nothing is said.
        record["why_not"] = ONLY_SHRUNK
        return DrawnSizing(file, "", record)
    beside = true_size.beside_person(rough=scale.rough)
    warped = true_size.warp_box(np.asarray(picture, np.uint8), (left, top, right, bottom), goal)
    if isinstance(warped, str):
        record["why_not"] = warped
        cannot = true_size.cannot_line(now / true, warped, beside)
        return _sizing_with_source(job, file, cannot, record)
    out, warp = warped
    record.update(s_done=warp[2], warp=list(warp))
    resized = save_picture(PIL.Image.fromarray(out), RESIZED_NAME)
    line = true_size.resized_line(now / true, (true / now) / warp[2], beside)
    return _sizing_with_source(job, resized, line, record)


def _sizing_with_source(job: Job, file: str, line: str, record: dict[str, object]) -> DrawnSizing:
    said = f"In this picture {line}."
    if note := tiny_product.rough_note(job):
        said += f" {note}"
    return DrawnSizing(file, said, record)
