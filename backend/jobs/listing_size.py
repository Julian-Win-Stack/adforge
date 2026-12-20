"""Read explicit product dimensions from the listing, once per product."""

import logging
import math
from dataclasses import dataclass
from typing import Literal

import PIL.Image
from django.conf import settings
from django.db import transaction
from pydantic import BaseModel, Field, FiniteFloat

from adforge import file_store
from gateway.gateway import call_model, charged_to
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import notices, page
from .library import LibraryEntry, library_of
from .models import Job, Product

logger = logging.getLogger(__name__)

PURPOSE = "read_listing_size"
FROM_LISTING = "listing"
MOST_PICTURES = 6
READER_INSTRUCTIONS = """\
This is a shop's listing for one product: {name}. List every size or measurement the listing
gives for the product. For each: the words as written, the number and unit, which part it
measures (the whole product, the main piece, a chain, cord or strap, the packaging, a pack count,
a clothing size), and where it stands ({where}).
When it is a ring size or a bracelet or bangle size, also give the width across in millimetres
that size stands for. List nothing the listing does not state. An empty list when it states none."""
TEXT_SOURCES = "the title, an option or variant name, the description"
PICTURE_SOURCE = "a picture"
PICTURE_INSTRUCTION = "Sizes printed in the listing's pictures count too."
PICTURE_LABEL = "Library picture {number}"
BUYER_PICKED_FIELD = "True when this is one of a set of sizes the buyer can choose from."

MM_PER_UNIT = {
    "mm": 1,
    "millimeter": 1,
    "millimeters": 1,
    "millimetre": 1,
    "millimetres": 1,
    "cm": 10,
    "centimeter": 10,
    "centimeters": 10,
    "centimetre": 10,
    "centimetres": 10,
    "m": 1000,
    "meter": 1000,
    "meters": 1000,
    "metre": 1000,
    "metres": 1000,
    "in": 25.4,
    "inch": 25.4,
    "inches": 25.4,
    '"': 25.4,
    "″": 25.4,
    "ft": 304.8,
    "foot": 304.8,
    "feet": 304.8,
    "'": 304.8,
    "′": 304.8,
    "yd": 914.4,
    "yard": 914.4,
    "yards": 914.4,
}
WHOLE_PARTS = ("whole product", "main piece")
WEARABLE_SIZES = ("ring size", "bracelet or bangle size")


class _Listing(Handoff):
    product_url: str
    title: str
    options: list[str]
    page_text: str


class _Measurement(BaseModel):
    words: str
    number: FiniteFloat
    unit: str
    part: Literal[
        "whole product",
        "main piece",
        "chain, cord or strap",
        "band or wire",
        "packaging",
        "pack count",
        "clothing size",
        "ring size",
        "bracelet or bangle size",
        "other",
    ]
    where: str
    buyer_picked: bool = Field(description=BUYER_PICKED_FIELD)
    width_mm: FiniteFloat | None

    def as_mm(self) -> float | None:
        if self.part in WEARABLE_SIZES:
            mm = self.width_mm
        elif self.part in WHOLE_PARTS:
            mm = self.number * MM_PER_UNIT.get(self.unit.strip().casefold().rstrip("."), 0)
        else:
            return None
        return mm if mm is not None and math.isfinite(mm) and mm > 0 else None


class _Answer(BaseModel):
    measurements: list[_Measurement]


@dataclass(frozen=True)
class _Size:
    longest_mm: float | None
    range_mm: list[float]


def keep(job: Job, product: Product) -> bool:
    """Keep any listed size and range. True when a size is already available or was saved."""
    if product.longest_side_mm is not None:
        return True
    if not settings.LISTING_PRODUCT_SIZE:
        return False
    try:
        size = _read(job, product)
    except Exception as error:
        logger.exception("Product %s: the listing's size could not be read", product.pk)
        notices.post_once(
            product,
            notices.LISTING_SIZE_FAILED,
            f"The listing's size could not be read ({error or type(error).__name__}). "
            "The shop's photos are measured next.",
        )
        return False

    with transaction.atomic():
        kept = Product.objects.select_for_update().get(pk=product.pk)
        if kept.longest_side_mm is not None:
            return True
        if size.longest_mm is not None:
            kept.longest_side_mm = size.longest_mm
            kept.longest_side_from = FROM_LISTING
        kept.longest_side_range_mm = size.range_mm
        kept.save(update_fields=["longest_side_mm", "longest_side_from", "longest_side_range_mm"])
    return size.longest_mm is not None


def _read(job: Job, product: Product) -> _Size:
    answer = _recorded_answer(product) or _ask(job, product)
    lengths, choices = [], []
    for measurement in answer.measurements:
        if (mm := measurement.as_mm()) is not None:
            if measurement.buyer_picked or measurement.part in WEARABLE_SIZES:
                choices.append(mm)
            else:
                lengths.append(mm)
    return _Size(max(lengths, default=None), [min(choices), max(choices)] if choices else [])


def _recorded_answer(product: Product) -> _Answer | None:
    """Recover the receipt across ads, including an attempt interrupted after dispatch."""
    attempt = ModelCall.objects.filter(
        job__product=product, purpose=PURPOSE, handoff__product_url=product.product_url
    ).last()
    if attempt is None:
        return None
    if attempt.outcome == ModelCall.Outcome.SUCCEEDED:
        return _Answer.model_validate(attempt.output)
    raise ValueError(attempt.error or "the worker stopped before the listing reader answered")


def _ask(job: Job, product: Product) -> _Answer:
    images = [
        Image(PICTURE_LABEL.format(number=item.number), item.file)
        for item in sorted(
            (item for item in library_of(job) if item.states_measurement),
            key=_pixel_area,
            reverse=True,
        )[:MOST_PICTURES]
    ]
    title = _title(product)
    where = f"{TEXT_SOURCES}, {PICTURE_SOURCE}" if images else TEXT_SOURCES
    instructions = READER_INSTRUCTIONS.format(name=title, where=where)
    if images:
        instructions = f"{instructions}\n{PICTURE_INSTRUCTION}"
    with charged_to(None):
        return call_model(
            job=job,
            purpose=PURPOSE,
            instructions=instructions,
            handoff=_Listing(
                product_url=product.product_url,
                title=title,
                options=product.product_options,
                page_text=product.page_text_full or product.page_text,
            ),
            output=_Answer,
            images=images,
            full_size_images=True,
            single_attempt=True,
            save_intent=True,
        )


def _title(product: Product) -> str:
    content = file_store.read_if_kept(product.page_html_key) if product.page_html_key else None
    if content:
        url = product.page_final_url or product.product_url
        if title := page.parse(
            page.Download(url, content, "text/html", None), only_page_product=True
        ).name:
            return title
    return product.product_name or "the product on the page"


def _pixel_area(item: LibraryEntry) -> int:
    with file_store.opened(item.file) as stored, PIL.Image.open(stored) as picture:
        return picture.width * picture.height
