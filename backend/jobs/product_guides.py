"""Enlarged real-product guides (#1625): for a tiny product (jobs.tiny_product), the main part
cut out of the shop's real photos and enlarged, made once per Product and sent with every
drawing of the product that sends a real photo as the product.

In the shop's photos a tiny product's main part is only some 35 px tall, so the picture model
guesses its shape. On one 9 mm product (spec #1623), 6 of 10 drawn product pictures had a loop
or a hole the real one does not have; with the main part sent enlarged (about 250 px tall), 0
of 10. A guide is a square CUT_TIMES the main part's longer side, centred on it, kept inside
the photo, enlarged to SIDE.

Other code asks for a job's guides with `of_job` (maybe none, never raising)."""

import io
import logging
from collections.abc import Iterable
from dataclasses import asdict, dataclass

import PIL.Image
import PIL.ImageOps
from pydantic import BaseModel

from adforge import file_store
from gateway.gateway import call_model, charged_to
from gateway.types import Handoff, Image

from . import as_the_product, job_locks, notices, tiny_product
from .models import Job, Product

logger = logging.getLogger(__name__)

PURPOSE = "find_product_in_photo"
# A guide's side in pixels after enlarging.
SIDE = 1024
# A guide is a square this many times the main part's longer side: room around it for the
# picture model to read the part as the product.
CUT_TIMES = 4
# A photo whose main part has fewer real pixels than this on its longer side adds no shape
# when enlarged (spec #1623: the test product's true-colour photo held it at 36 px).
SMALLEST_PART = 60
MOST_GUIDES = 2
# The picture model takes at most this many pictures in one request; guides are left out first.
MOST_PICTURES = 16

FIND_INSTRUCTIONS = """Find the product named in the handoff in this real photo of it. Give a
tight box around the product's main part only: the part that carries its shape (such as a
pendant, a charm or the head of a tool), leaving out any chain, cord or strap that leads to
it. Give it as shares of the photo's width and height, 0 to 1 (left, top, right, bottom). If
the product is not in the photo, give a box of zero size."""

SHAPE_LINE = (
    "an enlarged real photo of the product's main part, for its exact shape and proportions: "
    "every part as wide and as thick as there, and no part it does not show. It is enlarged; "
    "the product's true size is in the other photos."
)
COLOUR_NOTE = " It shows the product's true colour."


class Box(BaseModel):
    left: float
    top: float
    right: float
    bottom: float


class _Found(BaseModel):
    box: Box


class _FindHandoff(Handoff):
    product_name: str
    photo: int


@dataclass(frozen=True)
class Guide:
    """One guide: its file, the real photo it was cut from, the main part's real pixels on its
    longer side there, and whether that photo is the one that shows the true colour."""

    file: str
    photo: int
    part_pixels: int
    true_colour: bool

    def line(self, number: int) -> str:
        """The drawing request's line for this guide as its picture `number`."""
        return f"Image {number}: {SHAPE_LINE}{COLOUR_NOTE if self.true_colour else ''}"


def of_job(job: Job) -> list[Guide]:
    """The job's product's guides, made once per product: none for a product that is not tiny,
    and none when making them fails (the drawing goes on as before). Never raises."""
    try:
        if not _is_tiny(job):
            return []
        return _kept_or_made(job)
    except Exception as error:
        logger.warning("Job %s: no product guide: %s", job.pk, error)
        return []


def for_drawing(job: Job, sent: Iterable[int | None], already: int) -> list[Guide]:
    """The guides to add to a drawing request that already holds `already` pictures, when the
    library numbers `sent` with it include a real photo of the product; as many as still fit
    MOST_PICTURES, the first guide first."""
    room = MOST_PICTURES - already
    if room <= 0 or not _is_tiny(job):
        return []
    real = {item.number for item in as_the_product.real_photos(job)}
    if real.isdisjoint(sent):
        return []
    return of_job(job)[:room]


def lines(guides: list[Guide], first: int) -> list[str]:
    """The guides' lines, numbered from picture `first`."""
    return [guide.line(number) for number, guide in enumerate(guides, first)]


def _is_tiny(job: Job) -> bool:
    """Read from the database: the look line that gives the size may have been written by
    another step since `job.product` was loaded."""
    return tiny_product.is_tiny(Product.objects.only("longest_side_mm").get(pk=job.product_id))


def _kept_or_made(job: Job) -> list[Guide]:
    photos = sorted(item.file for item in as_the_product.real_photos(job))
    # Two ads of one product drawing at the same time make the guides once.
    with job_locks.one_at_a_time(job_locks.PRODUCT_GUIDES_LOCK, str(job.product_id)):
        product = Product.objects.get(pk=job.product_id)
        kept = _kept(product, photos)
        if kept is not None:
            return kept
        made = _make(job)
        Product.objects.filter(pk=product.pk).update(
            product_guides={"photos": photos, "guides": [asdict(guide) for guide in made]}
        )
        return made


def _kept(product: Product, photos: list[str]) -> list[Guide] | None:
    """The saved guides, when they were cut from exactly these real photos."""
    saved = product.product_guides or {}
    if saved.get("photos") != photos:
        return None
    return [Guide(**guide) for guide in saved.get("guides", [])]


def _make(job: Job) -> list[Guide]:
    sent = as_the_product.chosen(job, job.product_photos).photos
    true_colour = sent[0].number if sent else None
    found: list[tuple[int, str, Box, int]] = []
    for item in as_the_product.real_photos(job):
        try:
            box = _find(job, item.file, item.number)
        except Exception as error:  # one photo's failed find leaves that photo out
            logger.warning("Job %s: no main part found in photo %s: %s", job.pk, item.number, error)
            continue
        if box is not None:
            found.append((item.number, item.file, box, _part_pixels(item.file, box)))
    usable = [each for each in found if each[3] >= SMALLEST_PART]
    if not usable:
        counts = ", ".join(f"photo {number}: {pixels} px" for number, _, _, pixels in found)
        notices.post_once(
            job,
            notices.PRODUCT_GUIDE_MISSING,
            "No enlarged guide of the tiny product was made: its main part was not found, or "
            f"is under {SMALLEST_PART} px, in every real photo ({counts or 'none found'}).",
        )
        return []
    chosen = [max(usable, key=lambda each: each[3])]
    colour = next((each for each in usable if each[0] == true_colour), None)
    if colour is not None and colour[0] != chosen[0][0]:
        chosen.append(colour)
    return [
        Guide(
            file=_cut(file, box, f"products/{job.product_id}/guides/photo-{number}.png"),
            photo=number,
            part_pixels=pixels,
            true_colour=number == true_colour,
        )
        for number, file, box, pixels in chosen[:MOST_GUIDES]
    ]


def _find(job: Job, key: str, number: int) -> Box | None:
    """The main part's box in real photo `number`, or None when it isn't there. Paid once per
    product's photo, recorded against the job like the look line's calls."""
    with charged_to(None):
        box = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=FIND_INSTRUCTIONS,
            handoff=_FindHandoff(product_name=job.product.product_name, photo=number),
            output=_Found,
            images=[Image(f"Real photo {number}", key)],
            pay_once=True,
        ).box
    left, right = sorted((max(0.0, box.left), min(1.0, box.right)))
    top, bottom = sorted((max(0.0, box.top), min(1.0, box.bottom)))
    if right - left < 0.002 or bottom - top < 0.002:
        return None
    return Box(left=left, top=top, right=right, bottom=bottom)


def _open(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return PIL.ImageOps.exif_transpose(opened).convert("RGB")


def _part_pixels(key: str, box: Box) -> int:
    width, height = _open(key).size
    return round(max((box.right - box.left) * width, (box.bottom - box.top) * height))


def square(size: tuple[int, int], box: Box) -> tuple[int, int, int]:
    """(left, top, side) of a square CUT_TIMES the box's longer side, centred on it, kept
    inside a picture of `size`."""
    width, height = size
    longer = max((box.right - box.left) * width, (box.bottom - box.top) * height)
    side = min(round(CUT_TIMES * longer), width, height)
    centre_x = (box.left + box.right) / 2 * width
    centre_y = (box.top + box.bottom) / 2 * height
    left = min(max(round(centre_x - side / 2), 0), width - side)
    top = min(max(round(centre_y - side / 2), 0), height - side)
    return left, top, side


def _cut(key: str, box: Box, name: str) -> str:
    picture = _open(key)
    left, top, side = square(picture.size, box)
    guide = picture.crop((left, top, left + side, top + side)).resize(
        (SIDE, SIDE), PIL.Image.Resampling.LANCZOS
    )
    data = io.BytesIO()
    guide.save(data, format="PNG")
    return file_store.save(name, data.getvalue())
