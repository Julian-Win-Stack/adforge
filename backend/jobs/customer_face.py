"""A customer's picture with a face, kept as a shot (spec #1806 Pieces 11 and 15; prototype).

The customer's head, face and hair, becomes the ad's person's head; everything else stays the
customer's own pixels. A vision model gives the box of the head of the person who uses or
wears the product; an inpainting tool sold for paid use (Ideogram Character, on Replicate)
redraws an ellipse over that box from the ad's person's portrait; code lays its result back
through the soft-edged ellipse, so body, hands, product and place are the picture's own. Every
customer picture is changed from the same portrait, and the portrait itself never changes."""

import io
from dataclasses import dataclass

import PIL.Image
import PIL.ImageDraw
import PIL.ImageFilter
from pydantic import BaseModel, Field

from adforge import file_store
from adforge.retry import OutsideServiceDown
from gateway.gateway import UnreadableImage, call_model, swap_face
from gateway.types import (
    BlockedBySafetyFilter,
    FaceSwapFailed,
    Handoff,
    Image,
    ModelRequestFailed,
    UnusableReply,
)

from . import cast as ad_cast
from .job_locks import FACE_SWAP_LOCK, LIBRARY_LOCK, one_at_a_time
from .library import FaceSwapped, LibraryEntry, PictureLabel, add_to_library, entry
from .models import Job

SWAP_PURPOSE = "swap_customer_face"
HEAD_PURPOSE = "find_customer_head"
# The by-hand laying (Dec 17 2026): the tool's picture is laid back through the ellipse with
# an edge blurred this many pixels.
SOFT_EDGE = 4
# The ellipse is grown by this share of the box's size on each side, so hair at the box's
# corners is inside it (Claude's number, from the real run of Piece 15).
HEAD_PAD = 0.08

HEAD_INSTRUCTIONS = """You are shown one photo of a shop's product in use. The product is \
named in product_name. Find the person who uses, holds or wears the product, and give the box \
of that person's whole head: face, hair, ears and any hat, with nothing cut off. Give each side \
in percent of the photo's width (left, right) or height (top, bottom), 0 at the top left. \
found is false when no such person's head is in the photo. Also give the box of every part of \
the product that lies on or in front of that head's box (product_left, product_top, \
product_right, product_bottom, the same way); product_over_head is false when no part of the \
product is there."""

# The by-hand sentence that ends the tool's prompt (Dec 17 2026, Julian: "all's good"), and
# the head's direction (design thread, Dec 17 2026: the boxer's head turned to the camera).
PROMPT_END = (
    "The head and hair match the surrounding photo's light, sharpness and grain; the head is "
    "the same size as before. The head keeps the direction and tilt it has in the photo and "
    "looks where it looked."
)
# The product's box is cut out of the mask grown by this share of its size on each side, so
# the product stays the photo's own pixels (design thread, Dec 17 2026).
PRODUCT_MARGIN = 0.10
# Less of the ellipse than this share left after the product is cut out: no swap (the
# design thread's pick), handled as a failed swap.
LEAST_HEAD_LEFT = 0.5


class _HeadHandoff(Handoff):
    product_name: str


class _Head(BaseModel):
    found: bool = Field(description="Whether the head of the person using the product shows.")
    left: float = Field(ge=0, le=100)
    top: float = Field(ge=0, le=100)
    right: float = Field(ge=0, le=100)
    bottom: float = Field(ge=0, le=100)
    product_over_head: bool = Field(
        description="Whether any part of the product lies on or in front of the head's box."
    )
    product_left: float = Field(ge=0, le=100)
    product_top: float = Field(ge=0, le=100)
    product_right: float = Field(ge=0, le=100)
    product_bottom: float = Field(ge=0, le=100)


@dataclass(frozen=True)
class Faced:
    """What draw-around lays: the customer's picture with the ad's person's head."""

    file: str
    library_number: int


type Box = tuple[int, int, int, int]


def head_box(job: Job, item: LibraryEntry) -> tuple[Box, Box | None] | None:
    """The boxes, in pixels, of the head of the person using the product in `item` and of the
    product where it lies over that head (None when it doesn't); None when the model finds no
    head. Asked once per job and picture."""
    try:
        answer = call_model(
            job=job,
            purpose=HEAD_PURPOSE,
            instructions=HEAD_INSTRUCTIONS,
            handoff=_HeadHandoff(product_name=job.product.product_name or "the product"),
            output=_Head,
            images=[Image("Photo", item.file)],
            pay_once=True,
        )
    except (UnusableReply, UnreadableImage, BlockedBySafetyFilter, ModelRequestFailed) as error:
        raise FaceSwapFailed(f"the head could not be found ({error})") from error
    if not answer.found or answer.right <= answer.left or answer.bottom <= answer.top:
        return None
    with PIL.Image.open(io.BytesIO(file_store.read(item.file))) as opened:
        width, height = opened.size

    def pixels(left: float, top: float, right: float, bottom: float) -> Box:
        return (
            round(left * width / 100),
            round(top * height / 100),
            round(right * width / 100),
            round(bottom * height / 100),
        )

    head = pixels(answer.left, answer.top, answer.right, answer.bottom)
    product = None
    if (
        answer.product_over_head
        and answer.product_right > answer.product_left
        and answer.product_bottom > answer.product_top
    ):
        product = pixels(
            answer.product_left, answer.product_top, answer.product_right, answer.product_bottom
        )
    return head, product


def mask(size: tuple[int, int], box: Box, product: Box | None = None) -> PIL.Image.Image:
    """Black ellipse over the head's box, grown by HEAD_PAD, white elsewhere, with the
    product's box, grown by PRODUCT_MARGIN, cut out of it: the tool's mask (black is what it
    redraws), so the product is never redrawn."""
    left, top, right, bottom = box
    pad_x, pad_y = (right - left) * HEAD_PAD, (bottom - top) * HEAD_PAD
    drawn = PIL.Image.new("L", size, 255)
    PIL.ImageDraw.Draw(drawn).ellipse(
        (left - pad_x, top - pad_y, right + pad_x, bottom + pad_y), fill=0
    )
    if product is not None:
        PIL.ImageDraw.Draw(drawn).rectangle(product_cut(product), fill=255)
    return drawn


def _black(image: PIL.Image.Image) -> int:
    return sum(image.histogram()[:128])


def laid_back(
    picture: PIL.Image.Image,
    made: PIL.Image.Image,
    ellipse: PIL.Image.Image,
    product: Box | None = None,
) -> PIL.Image.Image:
    """The tool's picture laid into `picture` through the soft-edged ellipse only; inside the
    product's cut (`product`, the box mask cut out) nothing of it reaches, not even the soft
    edge."""
    soft = ellipse.point(lambda value: 255 - value).filter(PIL.ImageFilter.GaussianBlur(SOFT_EDGE))
    if product is not None:
        PIL.ImageDraw.Draw(soft).rectangle(product_cut(product), fill=0)
    return PIL.Image.composite(made.resize(picture.size), picture, soft)


def product_cut(product: Box) -> tuple[float, float, float, float]:
    """The product's box grown by PRODUCT_MARGIN: the part of the picture kept as it is."""
    p_left, p_top, p_right, p_bottom = product
    m_x, m_y = (p_right - p_left) * PRODUCT_MARGIN, (p_bottom - p_top) * PRODUCT_MARGIN
    return (p_left - m_x, p_top - m_y, p_right + m_x, p_bottom + m_y)


def swapped(job: Job, original: LibraryEntry, portrait_file: str) -> LibraryEntry:
    """`original` with its user's head changed to the head in `portrait_file`: a library
    version, made once per picture and portrait (a swap paid for before a restart is kept)."""
    source = FaceSwapped(of=original.number, portrait=portrait_file)
    with one_at_a_time(FACE_SWAP_LOCK, f"{job.product_id}:{original.number}"):
        row = job.product.library.filter(source=source.model_dump()).order_by("number").first()
        if row is not None:
            return entry(row)
        try:
            box = head_box(job, original)
        except OutsideServiceDown as error:
            raise FaceSwapFailed(f"the head could not be found ({error})") from error
        if box is None:
            raise FaceSwapFailed("no head of a person using the product was found")
        head, product = box
        with PIL.Image.open(io.BytesIO(file_store.read(original.file))) as opened:
            picture = opened.convert("RGB")
        ellipse = mask(picture.size, head, product)
        if product is not None and _black(ellipse) < LEAST_HEAD_LEFT * _black(
            mask(picture.size, head)
        ):
            raise FaceSwapFailed("the product covers most of the head")
        out = io.BytesIO()
        ellipse.save(out, format="PNG")
        mask_file = file_store.save("head-mask.png", out.getvalue())
        sentence = " ".join(original.label.split())
        if sentence and not sentence.endswith((".", "!", "?")):
            sentence += "."
        made_file = swap_face(
            job=job,
            purpose=SWAP_PURPOSE,
            face=portrait_file,
            picture=original.file,
            mask=mask_file,
            prompt=f"{sentence} {PROMPT_END}".strip(),
        )
        with PIL.Image.open(io.BytesIO(file_store.read(made_file))) as made:
            result = laid_back(picture, made.convert("RGB"), ellipse, product)
        out = io.BytesIO()
        result.save(out, format="PNG")
        file = file_store.save("head-swapped.png", out.getvalue())
        label = PictureLabel.model_validate(
            original.model_dump(include=set(PictureLabel.model_fields))
        )
        with one_at_a_time(LIBRARY_LOCK, str(job.product_id)):
            return add_to_library(job, file, label, source)


def for_draw_around(job: Job, original: LibraryEntry, person: str) -> Faced | None:
    """The customer's picture `original` with `person`'s head, ready to lay; None when
    `person` has no portrait yet."""
    portrait = ad_cast.portrait(job, person)
    if portrait is None:
        return None
    made = swapped(job, original, portrait.file)
    return Faced(made.file, made.number)


def told(person: str, number: int, swapped_number: int) -> str:
    """What the answer says about the head."""
    return (
        f"Code replaced the customer's head (face and hair) in library item {number} with "
        f"{person}'s (library item {swapped_number}); body, product and place stay as "
        "photographed."
    )
