"""Replace the head in a customer frame before the scene is drawn around it."""

import hashlib
import io
from dataclasses import dataclass

from PIL import Image as PILImage
from PIL import ImageChops, ImageDraw, ImageFilter, ImageOps
from pydantic import BaseModel, Field

from adforge import file_store
from adforge.retry import OutsideServiceDown
from gateway.gateway import UnreadableImage, call_model, swap_face
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    FaceSwapFailed,
    Handoff,
    Image,
    ModelRequestFailed,
    NotSetUp,
    RefusedForMoney,
    UnusableReply,
)

from . import as_the_product, library_items
from .job_locks import FACE_SWAP_LOCK, LIBRARY_LOCK, one_at_a_time
from .library import (
    FaceSwapped,
    LibraryEntry,
    LookFrame,
    OwnerPhoto,
    PagePhoto,
    PictureLabel,
    add_to_library,
    entry,
)
from .models import Job, LibraryItem

SWAP_PURPOSE = "swap_customer_face"
HEAD_PURPOSE = "find_customer_head"
HEAD_PAD = 0.08
PRODUCT_PAD = 0.10
SOFT_EDGE = 4

HEAD_INSTRUCTIONS = """You are shown one photo of a shop's product in use. The product is \
named in product_name. Find the person who uses, holds or wears the product, and give the box \
of that person's whole head: face, hair, ears and any hat, with nothing cut off. Give each side \
in percent of the photo's width (left, right) or height (top, bottom), 0 at the top left. \
found is false when no such person's head is in the photo. Also give the box of every part of \
the product that lies on or in front of that head's box (product_left, product_top, \
product_right, product_bottom, the same way); product_over_head is false when no part of the \
product is there."""

PROMPT = "Replace the head under the mask with the person in the reference portrait."
PROMPT_END = (
    "The head and hair match the surrounding photo's light, sharpness and grain; the head is "
    "the same size as before. The head keeps the direction and tilt it has in the photo and "
    "looks where it looked."
)
SOURCE_FACT = (
    "From a customer's video on the shop's page: a face in it is redrawn as the ad's cast member."
)
REPLACED = (
    "Code replaced the customer's head (face and hair) in library item {number} with "
    "{person}'s (library item {version}); body, product and place stay as photographed."
)
FALLBACK = (
    "Code could not replace the customer's head in library item {number} on its own, "
    "so code removed the original face pixels and asked the picture model to draw {person}."
)


class _HeadRequest(Handoff):
    product_name: str


class _Head(BaseModel):
    found: bool = Field(description="Whether the head of the person using the product shows.")
    left: float = Field(ge=0, le=100)
    top: float = Field(ge=0, le=100)
    right: float = Field(ge=0, le=100)
    bottom: float = Field(ge=0, le=100)
    product_over_head: bool
    product_left: float = Field(ge=0, le=100)
    product_top: float = Field(ge=0, le=100)
    product_right: float = Field(ge=0, le=100)
    product_bottom: float = Field(ge=0, le=100)


type Box = tuple[int, int, int, int]


class _HeadEditUnavailable(FaceSwapFailed):
    """The paid edit failed after a head box was obtained."""

    def __init__(self, reason: str, head: Box) -> None:
        super().__init__(reason)
        self.head = head


@dataclass(frozen=True)
class HeadMask:
    ellipse: PILImage.Image
    protected: Box | None

    def lay_back(self, photo: PILImage.Image, edited: PILImage.Image) -> PILImage.Image:
        """Fade the head into the original while keeping every protected product pixel."""
        alpha = ImageOps.invert(self.ellipse).filter(ImageFilter.GaussianBlur(SOFT_EDGE))
        if self.protected is not None:
            ImageDraw.Draw(alpha).rectangle(self.protected, fill=0)
        return PILImage.composite(
            edited.resize(photo.size, PILImage.Resampling.LANCZOS), photo, alpha
        )


def must_replace(job: Job, original: LibraryEntry) -> bool:
    source = original.source
    return (
        isinstance(source, LookFrame)
        and source.customer
        and as_the_product.frame_face_status(job, source) is not False
    )


def _padded(box: Box, margin: float) -> Box:
    left, top, right, bottom = box
    dx, dy = round(margin * (right - left)), round(margin * (bottom - top))
    return left - dx, top - dy, right + dx, bottom + dy


def head_mask(size: tuple[int, int], head: Box, product: Box | None) -> HeadMask:
    """Black pixels are editable; protect the part of the product crossing the head."""
    ellipse = PILImage.new("L", size, 255)
    drawn = ImageDraw.Draw(ellipse)
    drawn.ellipse(_padded(head, HEAD_PAD), fill=0)
    protected = _padded(product, PRODUCT_PAD) if product is not None else None
    if protected is not None:
        before = ellipse.histogram()[0]
        drawn.rectangle(protected, fill=255)
        if ellipse.histogram()[0] < before / 2:
            raise FaceSwapFailed("less than half the head is clear of the product")
    return HeadMask(ellipse, protected)


def _head_boxes(job: Job, item: LibraryEntry, size: tuple[int, int]) -> tuple[Box, Box | None]:
    try:
        head = call_model(
            job=job,
            purpose=HEAD_PURPOSE,
            instructions=HEAD_INSTRUCTIONS,
            handoff=_HeadRequest(product_name=job.product.product_name or "the product"),
            output=_Head,
            images=[Image("Customer frame", item.file)],
            pay_once=True,
        )
    except (
        AnswerTookTooLong,
        BlockedBySafetyFilter,
        ModelRequestFailed,
        NotSetUp,
        OutsideServiceDown,
        RefusedForMoney,
        UnreadableImage,
        UnusableReply,
    ) as error:
        raise FaceSwapFailed(f"the head could not be found ({error})") from error

    def pixels(left: float, top: float, right: float, bottom: float) -> Box:
        width, height = size
        box = (
            round(left * width / 100),
            round(top * height / 100),
            round(right * width / 100),
            round(bottom * height / 100),
        )
        if box[0] >= box[2] or box[1] >= box[3]:
            raise FaceSwapFailed("the head finder returned an empty box")
        return box

    if not head.found:
        raise FaceSwapFailed("the head finder did not find the customer's head")
    box = pixels(head.left, head.top, head.right, head.bottom)
    try:
        product = (
            pixels(head.product_left, head.product_top, head.product_right, head.product_bottom)
            if head.product_over_head
            else None
        )
    except FaceSwapFailed as error:
        raise _HeadEditUnavailable(str(error), box) from error
    return box, product


def _opened(key: str) -> PILImage.Image:
    try:
        with PILImage.open(io.BytesIO(file_store.read(key))) as image:
            return ImageOps.exif_transpose(image).convert("RGB")
    except (OSError, PILImage.DecompressionBombError) as error:
        raise FaceSwapFailed("a picture for the head edit could not be read") from error


def _png(image: PILImage.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _cached(job: Job, source: FaceSwapped) -> LibraryItem | None:
    return job.product.library.filter(source=source.model_dump()).first()


def has_portrait_or_swap(job: Job, original: LibraryEntry, portrait: str) -> bool:
    """A removed portrait can still be used via the head edit already paid for."""
    if file_store.used(portrait):
        return True
    found = _cached(job, FaceSwapped(of=original.number, portrait=portrait))
    return found is not None and file_store.used(found.file)


def swapped(job: Job, original: LibraryEntry, portrait: str) -> LibraryEntry:
    """Keep the masked edit once for a pair of a library picture and a cast portrait."""
    source = FaceSwapped(of=original.number, portrait=portrait)
    with one_at_a_time(FACE_SWAP_LOCK, f"{job.product_id}:{original.number}"):
        found = _cached(job, source)
        if found is not None:
            _opened(found.file)
            return entry(found)

        _opened(portrait)
        photo = _opened(original.file)
        head, product = _head_boxes(job, original, photo.size)
        try:
            mask = head_mask(photo.size, head, product)
            mask_bytes = _png(mask.ellipse)
            digest = hashlib.sha256(mask_bytes).hexdigest()
            mask_file = file_store.save_once(
                f"customer-head-mask-{job.product_id}-{original.number}-{digest}.png",
                lambda: mask_bytes,
                whole=file_store.whole_picture,
            )
            edited = swap_face(
                job=job,
                purpose=SWAP_PURPOSE,
                face=portrait,
                picture=original.file,
                mask=mask_file,
                prompt=f"{PROMPT} {PROMPT_END}",
            )
            final = mask.lay_back(photo, _opened(edited))
            if ImageChops.difference(photo, final).getbbox() is None:
                raise FaceSwapFailed("the head edit returned the original picture unchanged")
        except (
            FaceSwapFailed,
            OutsideServiceDown,
            BlockedBySafetyFilter,
            NotSetUp,
            RefusedForMoney,
            OSError,
        ) as error:
            raise _HeadEditUnavailable(str(error), head) from error
        file = file_store.save("customer-head-swapped.png", _png(final))
        label = PictureLabel.model_validate(
            original.model_dump(include=set(PictureLabel.model_fields))
        )
        with one_at_a_time(LIBRARY_LOCK, str(job.product_id)):
            return add_to_library(job, file, label, source)


@dataclass(frozen=True)
class SafeFallback:
    file: str
    has_scene_pixels: bool


def safe_fallback(
    original: LibraryEntry, size: tuple[int, int], error: FaceSwapFailed
) -> SafeFallback:
    """Remove the entire expanded head box; without a box use none of the source pixels."""
    if isinstance(error, _HeadEditUnavailable):
        try:
            photo = _opened(original.file)
        except FaceSwapFailed:
            pass
        else:
            ImageDraw.Draw(photo).rectangle(_padded(error.head, HEAD_PAD), fill=(128, 128, 128))
            return SafeFallback(file_store.save("customer-head-redacted.png", _png(photo)), True)
    grey = PILImage.new("RGB", size, (128, 128, 128))
    return SafeFallback(file_store.save("customer-frame-hidden.png", _png(grey)), False)


def faceless_reference(job: Job, original: LibraryEntry, colour: str) -> str | None:
    """A separate shop photo usable as product evidence when the source frame is hidden."""
    candidates = library_items.originals(job)
    original_bytes = file_store.read_if_kept(original.file)
    for item in sorted(candidates, key=lambda item: item.colour != colour):
        if item.file == original.file or item.alone != "yes" or item.kind in ("chart", "how-to"):
            continue
        if isinstance(item.source, PagePhoto):
            recorded = job.product.photos.filter(
                position=item.source.photo, file=item.file, from_customer=False
            )
        elif isinstance(item.source, OwnerPhoto):
            recorded = job.product.photos.filter(file=item.source.original, from_customer=False)
        else:
            continue
        if not recorded.filter(has_face=False).exists() or recorded.filter(has_face=True).exists():
            continue
        content = file_store.read_if_kept(item.file)
        if content is not None and content != original_bytes:
            return item.file
    return None
