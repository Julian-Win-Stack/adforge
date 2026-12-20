"""Keep a short, varied set of a product page's usable customer photos."""

import hashlib
import io
import mimetypes
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Annotated, Literal

import numpy as np
from django.db import connection
from PIL import Image as PillowImage
from PIL import ImageOps
from pydantic import BaseModel, Field, ValidationError, field_validator

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model, charged_to
from gateway.models import ModelCall
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Handoff,
    Image,
    ModelRequestFailed,
    NotSetUp,
    RefusedForMoney,
    UnusableReply,
)

from . import notices, page, photo_polish, photo_quality, photos
from .models import Job
from .threads import closing_its_connection

PURPOSE = "screen_customer_photo"
QUESTION = (
    "The first picture is a customer's photo from the reviews of a shop's product page. "
    "The pictures after it are the shop's own photos of the product: {name}.\n"
    "Answer about the customer's photo:\n"
    "- same_product: is the product in it the same product as in the shop's photos "
    "(the same thing, not another item, not something else)? yes, no, or cant_tell.\n"
    "- box: a tight box around the part of the product that can be seen, as percent of the "
    "photo's width and height (left, top, right, bottom, 0 to 100). A box of zero size "
    "if it is not there.\n"
    "- sharp: is that part sharp enough to see its details? yes or no.\n"
    "- side: which side of the product faces the camera.\n"
    "- how: how the product is in the photo.\n"
    "- colour: the product's colour, one or two words."
)
CUSTOMER_LABEL = "Customer's photo:"
SHOP_LABEL = "Shop photo {number}:"
MAX_LOOKS = 30
MAX_KEPT = 12
LOOKS_AT_ONCE = 8
BLACK_BAR_LEVEL = 16
DROP_TEXT = {
    "no_shop_photos": "there were no shop photos for comparison",
    "different_product": "they showed a different product",
    "uncertain_product": "the product could not be identified",
    "unsharp": "the visible product was not sharp enough",
    "too_few_pixels": "the visible product had too few real pixels",
    "same_group": "another photo shows the same thing",
    "over_keep_limit": "the library reached the customer photo limit for the page",
}

type Percent = Annotated[float, Field(ge=0, le=100, strict=True)]


class Look(BaseModel):
    same_product: Literal["yes", "no", "cant_tell"]
    box: list[Percent] = Field(min_length=4, max_length=4)
    sharp: Literal["yes", "no"]
    side: Literal["front", "back", "left", "right", "top", "bottom", "inside", "none"]
    how: Literal[
        "worn", "held", "lying or standing alone", "beside other things", "in its packaging"
    ]
    colour: str

    @field_validator("box")
    @classmethod
    def _ordered_box(cls, box: list[float]) -> list[float]:
        left, top, right, bottom = box
        if right < left or bottom < top:
            raise ValueError("the box must go left to right and top to bottom")
        return box


@dataclass(frozen=True)
class CustomerPhoto:
    source_url: str
    content: bytes


@dataclass(frozen=True)
class _ReadyPhoto:
    source_url: str
    file: str
    measured: photo_quality.PhotoMeasure


@dataclass(frozen=True)
class KeptPhoto:
    source_url: str
    file: str
    look: Look
    product_pixels: float


@dataclass(frozen=True)
class ScreenResult:
    photos: tuple[KeptPhoto, ...]
    looked_at: int
    passed: int
    dropped: dict[str, int]

    @property
    def kept(self) -> int:
        return len(self.photos)


def screen(
    job: Job, product_name: str, shop_files: Sequence[str], customer_files: Sequence[CustomerPhoto]
) -> ScreenResult:
    """Compare the first 30 customer photos to up to three shop photos.

    The page job owns the run for its product. Call after releasing its database locks.
    Saved attempts prevent paying twice if a worker stops before adding the kept photos.
    """
    if not customer_files:
        return ScreenResult((), 0, 0, {})
    if not shop_files:
        no_shop_photos = {"no_shop_photos": len(customer_files)}
        _record_drops(job, no_shop_photos)
        return ScreenResult((), 0, 0, no_shop_photos)
    if connection.in_atomic_block:
        raise RuntimeError("Screen customer photos outside the page's transaction")
    shop = [
        Image(SHOP_LABEL.format(number=number), file)
        for number, file in enumerate(shop_files[:3], start=1)
    ]
    dropped: Counter[str] = Counter()
    if len(customer_files) > MAX_LOOKS:
        dropped["over_look_limit"] = len(customer_files) - MAX_LOOKS
    page_key = hashlib.sha256(job.product.product_url.encode()).hexdigest()
    folder = f"products/{job.product_id}/customer-photos/{page_key}"
    prepared = [
        ready
        for photo in customer_files[:MAX_LOOKS]
        if (ready := _prepare(job, photo, folder, dropped)) is not None
    ]
    answers = _look_at_files(job, product_name, prepared, shop)
    passed: list[KeptPhoto] = []
    for photo in prepared:
        answer = answers[photo.file]
        if isinstance(answer, str):
            notices.post_notice(
                job,
                notices.CUSTOMER_PHOTO_LOOK_UNANSWERED,
                f"The look at the customer photo at {photo.source_url} was unanswered ({answer}).",
                Message.Level.PROBLEM,
            )
            dropped["unanswered"] += 1
            continue
        pixels = _product_pixels(answer, photo.measured)
        if reason := _drop_reason(answer, pixels):
            dropped[reason] += 1
        else:
            passed.append(KeptPhoto(photo.source_url, photo.file, answer, pixels))
    kept = _select(passed, dropped)
    _record_drops(job, dropped)
    return ScreenResult(kept, len(prepared), len(passed), dict(dropped))


def _prepare(
    job: Job, photo: CustomerPhoto, folder: str, dropped: Counter[str]
) -> _ReadyPhoto | None:
    if len(photo.content) > page.MAX_PHOTO_BYTES:
        _unreadable(job, photo, "it was over the page photo size limit")
        dropped["oversized"] += 1
        return None
    try:
        readable = photos.readable(photo.content)
        if readable is None:
            raise ValueError("not a picture")
        cleaned = _without_black_bars(readable)
        measured = photo_quality.measure(cleaned.content)
    except OSError, ValueError, PillowImage.DecompressionBombError:
        _unreadable(job, photo, "the file could not be opened as a picture")
        dropped["unreadable"] += 1
        return None
    extension = mimetypes.guess_extension(cleaned.content_type) or ""
    digest = hashlib.sha256(photo.content).hexdigest()
    file = f"{folder}/{digest}{extension}"
    if not file_store.used(file):
        file_store.keep_as(file, cleaned.content)
    return _ReadyPhoto(photo.source_url, file, measured)


def _without_black_bars(readable: photos.Readable) -> photos.Readable:
    """Strip two dark horizontal borders from an upright screenshot."""
    with PillowImage.open(io.BytesIO(readable.content)) as source:
        picture = ImageOps.exif_transpose(source)
    analysis = picture
    if picture.has_transparency_data:
        # A transparent edge looks white, so only opaque black borders count as bars.
        analysis = PillowImage.new("RGBA", picture.size, "white")
        analysis.alpha_composite(picture.convert("RGBA"))
    light = np.asarray(analysis.convert("L"))
    lit_rows = np.flatnonzero(light.max(axis=1) > BLACK_BAR_LEVEL)
    if not lit_rows.size or lit_rows[0] == 0 or lit_rows[-1] == picture.height - 1:
        return readable
    box = (0, int(lit_rows[0]), picture.width, int(lit_rows[-1]) + 1)
    png = io.BytesIO()
    cropped = picture.crop(box)
    if cropped.mode not in photos.PNG_MODES:
        cropped = cropped.convert("RGBA" if cropped.has_transparency_data else "RGB")
    cropped.save(png, format="PNG")
    return photos.Readable(png.getvalue(), "image/png")


def _select(passed: Sequence[KeptPhoto], dropped: Counter[str]) -> tuple[KeptPhoto, ...]:
    # Stable sorting makes the first on the page win equal measurements.
    by_pixels = sorted(range(len(passed)), key=lambda index: -passed[index].product_pixels)
    groups: dict[tuple[str, str, str], int] = {}
    for index in by_pixels:
        look = passed[index].look
        colour = "".join(look.colour.casefold().split())
        groups.setdefault((look.side, look.how, colour), index)
    if len(groups) < len(passed):
        dropped["same_group"] = len(passed) - len(groups)
    if len(groups) > MAX_KEPT:
        dropped["over_keep_limit"] = len(groups) - MAX_KEPT
    selected = list(groups.values())[:MAX_KEPT]
    return tuple(passed[index] for index in sorted(selected))


def _drop_reason(look: Look, pixels: float) -> str:
    if look.same_product == "no":
        return "different_product"
    if look.same_product == "cant_tell":
        return "uncertain_product"
    if look.sharp == "no":
        return "unsharp"
    if pixels < photo_polish.POLISH_MIN_PRODUCT_PIXELS:
        return "too_few_pixels"
    return ""


def _product_pixels(look: Look, measured: photo_quality.PhotoMeasure) -> float:
    left, top, right, bottom = look.box
    if right == left or bottom == top:
        return 0
    width = (right - left) * measured.width
    height = (bottom - top) * measured.height
    return round(max(width, height) / (100 * measured.enlargement), 6)


def _record_drops(job: Job, dropped: dict[str, int]) -> None:
    reasons = [
        f"{DROP_TEXT[reason]} ({count})" for reason, count in dropped.items() if reason in DROP_TEXT
    ]
    if reasons:
        notices.post_notice(
            job,
            notices.CUSTOMER_PHOTO_SCREEN_DROPS,
            f"Customer photos left out during screening because {', '.join(reasons)}.",
            Message.Level.INFO,
        )


def _unreadable(job: Job, photo: CustomerPhoto, reason: str) -> None:
    notices.post_notice(
        job,
        notices.CUSTOMER_PHOTO_UNREADABLE,
        f"The customer photo at {photo.source_url} was left out because {reason}.",
        Message.Level.INFO,
    )


def _look_at_files(
    job: Job, name: str, prepared: Sequence[_ReadyPhoto], shop: Sequence[Image]
) -> dict[str, Look | str]:
    files = dict.fromkeys(photo.file for photo in prepared)
    if len(files) <= 1:
        return {file: _look(job, name, file, shop) for file in files}
    with ThreadPoolExecutor(max_workers=LOOKS_AT_ONCE, thread_name_prefix="customer-look") as pool:
        asked = {
            file: pool.submit(
                copy_context().run, closing_its_connection, _look, job, name, file, shop
            )
            for file in files
        }
        return {file: result.result() for file, result in asked.items()}


def _look(job: Job, name: str, file: str, shop: Sequence[Image]) -> Look | str:
    shown = {"label": CUSTOMER_LABEL, "key": file}
    receipt = ModelCall.objects.filter(
        job__product_id=job.product_id, purpose=PURPOSE, images__contains=[shown]
    ).last()
    try:
        if receipt is not None:
            if receipt.outcome == ModelCall.Outcome.SUCCEEDED:
                return Look.model_validate(receipt.output)
            if receipt.outcome == ModelCall.Outcome.STARTED:
                return "previous request interrupted"
            return receipt.error.partition(":")[0] or "previous request failed"
        with charged_to(None):
            return call_model(
                job=job,
                purpose=PURPOSE,
                instructions=QUESTION.format(name=name),
                handoff=Handoff(),
                output=Look,
                images=[Image(CUSTOMER_LABEL, file), *shop],
                single_attempt=True,
                save_intent=True,
            )
    except (
        AnswerTookTooLong,
        BlockedBySafetyFilter,
        FileNotFoundError,
        ModelRequestFailed,
        NotSetUp,
        OutsideServiceDown,
        RefusedForMoney,
        UnreadableImage,
        UnusableReply,
        ValidationError,
    ) as error:
        return type(error).__name__
