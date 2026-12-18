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
found is false when no such person's head is in the photo."""

# The by-hand sentence that ends the tool's prompt (Dec 17 2026, Julian: "all's good").
PROMPT_END = (
    "The head and hair match the surrounding photo's light, sharpness and grain; the head is "
    "the same size as before."
)


class _HeadHandoff(Handoff):
    product_name: str


class _Head(BaseModel):
    found: bool = Field(description="Whether the head of the person using the product shows.")
    left: float = Field(ge=0, le=100)
    top: float = Field(ge=0, le=100)
    right: float = Field(ge=0, le=100)
    bottom: float = Field(ge=0, le=100)


@dataclass(frozen=True)
class Faced:
    """What draw-around lays: the customer's picture with the ad's person's head."""

    file: str
    library_number: int


def head_box(job: Job, item: LibraryEntry) -> tuple[int, int, int, int] | None:
    """The box, in pixels, of the head of the person using the product in `item`; None when
    the model finds none. Asked once per job and picture."""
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
    return (
        round(answer.left * width / 100),
        round(answer.top * height / 100),
        round(answer.right * width / 100),
        round(answer.bottom * height / 100),
    )


def mask(size: tuple[int, int], box: tuple[int, int, int, int]) -> PIL.Image.Image:
    """Black ellipse over the head's box, grown by HEAD_PAD, white elsewhere: the tool's
    mask (black is what it redraws)."""
    left, top, right, bottom = box
    pad_x, pad_y = (right - left) * HEAD_PAD, (bottom - top) * HEAD_PAD
    drawn = PIL.Image.new("L", size, 255)
    PIL.ImageDraw.Draw(drawn).ellipse(
        (left - pad_x, top - pad_y, right + pad_x, bottom + pad_y), fill=0
    )
    return drawn


def laid_back(picture: PIL.Image.Image, made: PIL.Image.Image, ellipse: PIL.Image.Image):  # type: ignore[no-untyped-def]
    """The tool's picture laid into `picture` through the soft-edged ellipse only."""
    soft = ellipse.point(lambda value: 255 - value).filter(PIL.ImageFilter.GaussianBlur(SOFT_EDGE))
    return PIL.Image.composite(made.resize(picture.size), picture, soft)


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
        with PIL.Image.open(io.BytesIO(file_store.read(original.file))) as opened:
            picture = opened.convert("RGB")
        ellipse = mask(picture.size, box)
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
            result = laid_back(picture, made.convert("RGB"), ellipse)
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
