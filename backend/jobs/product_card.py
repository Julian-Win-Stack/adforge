"""Write the four facts the ad shares across scenes, from the checked product page."""

import json
import logging
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from django.db import transaction
from pydantic import BaseModel, field_validator

from chat.models import Message, Session
from gateway.gateway import call_model, charged_to
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import job_locks, notices, page
from .models import Job, Product
from .threads import closing_its_connection

logger = logging.getLogger(__name__)

PURPOSE = "write_product_card"
PENDING = "pending"
READY = "ready"
FAILED = "failed"
NO_KNOWN_SIZE = "The Product card couldn't be written. Scenes will be drawn without a known size."
_SCREENSHOT_LABEL = "Checked page screenshot"
# The look line (jobs.product_look) as the Product card shows it to the Producer.
LOOK_LINE = (
    "Look line (the app's reading of the shop's real photos; code adds it to every drawing of the "
    "product; the owner can correct it): {look}"
)
CardLine = Literal["name", "brand", "real_size", "behaviour"]
_LINE_FIELDS: dict[CardLine, tuple[str, int | None]] = {
    "name": ("product_name", 200),
    "brand": ("brand", 200),
    "real_size": ("real_size", 300),
    "behaviour": ("product_behaviour", None),
}
_FACT_FIELDS = (*(field for field, _ in _LINE_FIELDS.values()), "real_size_estimated")
INSTRUCTIONS = """Write four short facts about the product this shop page offers: its name,
its brand, its real size, and how it behaves in ordinary use. Use the page text and the
product shown in the screenshot when there is one. Use measurements given on the page when
available. Label an estimate as such when its scale can be inferred from a visible reference;
leave the size empty when the information is insufficient. Describe physical behaviour that
can be supported by the page or the pictured product. Leave any unsupported field empty.
Only describe the product the page offers."""

_reading = ThreadPoolExecutor(max_workers=4, thread_name_prefix="product-card")


class ProductCard(BaseModel):
    name: str
    brand: str
    real_size: str
    estimated: bool
    behaviour: str

    @field_validator("name", "brand", "real_size", "behaviour")
    @classmethod
    def _one_line(cls, text: str) -> str:
        return " ".join(text.split())

    @property
    def size_words(self) -> str:
        estimate = " (an estimate from the photos)" if self.real_size and self.estimated else ""
        return self.real_size + estimate

    @property
    def has_facts(self) -> bool:
        return bool(self.name or self.brand or self.real_size or self.behaviour)


def card_of(source: Job | Product) -> ProductCard:
    """The saved Product card, including facts already kept by earlier planners."""
    product = source.product if isinstance(source, Job) else source
    return ProductCard(
        name=product.product_name,
        brand=product.brand,
        real_size=product.real_size,
        estimated=product.real_size_estimated,
        behaviour=product.product_behaviour,
    )


def for_producer(product: Product, *, with_look: bool = True) -> str:
    """Give the Producer the current accepted card, with the look line unless left out, or the
    reason its size is absent."""
    card = card_of(product)
    failure = NO_KNOWN_SIZE if product.product_card_status == FAILED and not card.real_size else ""
    look = look_for_producer(product) if with_look else ""
    if not card.has_facts and not look:
        return failure
    facts = (
        ("Name", card.name),
        ("Brand", card.brand),
        ("Real size", card.size_words),
        ("Physical behaviour", card.behaviour),
    )
    lines = ["Product card:", *(f"{label}: {value}" for label, value in facts if value)]
    if look:
        lines.append(look)
    if failure:
        lines.append(failure)
    return "\n".join(lines)


# Prototype (#1587): a product whose longest side is under this many millimetres is tiny.
TINY_MM = 30
TINY_LINE = (
    "Size in the picture: this product is about {mm:g} mm at its longest. The picture model "
    "draws a product this small exactly only when the frame is about a hand wide or closer, "
    "where it gets enough pixels; in a wider frame it gets a few dozen pixels and its shape "
    "drifts (parts thinner, added or missing). "
    + "{video} Wide shots still work for the moment between people when the product is not what "
    "the shot is there to show."
)
# Prototype (#1587, Julian Dec 11 2026): what the video model does to a tiny product. Measured on
# one cross necklace: thinned at 36 to 73 px of a 1920 px frame, held at 82 px and up, and held
# with its last frame pinned to a close picture.
VIDEO_FACT = (
    "The video model redraws a small product in every frame and thins it within seconds. It "
    "holds when the product is about twice as big in the frame, or when the clip's last frame is "
    "pinned to a close picture of the product. With a pinned last frame, keep the action small: "
    "everything that moves must end where that picture shows it."
)


def tiny_line(product: Product) -> str:
    """The tiny-product fact, or nothing when the size is unknown or not under TINY_MM."""
    mm = (product.product_look_parts or {}).get("longest_side_mm")
    if not isinstance(mm, int | float) or not 0 < mm < TINY_MM:
        return ""
    line = TINY_LINE.format(mm=round(float(mm), 1), video=VIDEO_FACT)
    if (product.product_look_parts or {}).get("longest_side_from") == "photos":
        # Prototype (size from the shop's photos): where the number came from.
        line = line.replace(
            "at its longest.",
            "at its longest, read from the shop's own photos of it worn (the page gives no size).",
            1,
        )
    return line


def look_for_producer(product: Product) -> str:
    """The Product card's Look line, or nothing before the look line is written; for a tiny
    product, followed by the tiny-product fact."""
    look = product.product_look.strip()
    if not look:
        return ""
    tiny = tiny_line(product)
    return LOOK_LINE.format(look=look) + (f"\n{tiny}" if tiny else "")


class CorrectionError(ValueError):
    """The correction cannot be applied to the current line."""


def literal_fragments(text: str, fragment: str) -> Iterator[re.Match[str]]:
    """Match a whole fragment, preserving characters such as decimal points and inch marks."""
    if not fragment:
        return iter(())
    return re.finditer(
        rf"(?<!\w)(?<!\d[.,]){re.escape(fragment)}(?!\w|[.,]\d|(?<=\d)[\"″'′°%])", text
    )


def correct(
    product: Product, line: CardLine, value: str, *, replaces: str | None = None
) -> Product | None:
    """Keep one corrected line on the checked product even if its page read is pending."""
    with transaction.atomic():
        kept = (
            Product.objects.select_for_update()
            .filter(pk=product.pk, product_url=product.product_url)
            .exclude(page_html_key="")
            .first()
        )
        if kept is None:
            return None
        field, limit = _LINE_FIELDS[line]
        retained_size_estimate = False
        if replaces is not None:
            current = getattr(card_of(kept), line)
            matches = list(literal_fragments(current, replaces))
            if len(matches) != 1:
                raise CorrectionError(
                    "give the exact words to replace, appearing once on that line."
                )
            match = matches[0]
            value = current[: match.start()] + value + current[match.end() :]
            retained_size_estimate = kept.real_size_estimated and replaces != current
        if limit is not None and len(value) > limit:
            raise CorrectionError("shorten the corrected line using the shop owner's words.")
        fields = ["product_card_corrected_lines"]
        if not kept.product_card_status and _finished(kept):
            # Older ads already have facts from the planner, with no page card status.
            kept.product_card_status = READY
            fields.append("product_card_status")
        setattr(kept, field, value)
        fields.append(field)
        if line == "real_size":
            kept.real_size_estimated = retained_size_estimate
            fields.append("real_size_estimated")
        if line not in kept.product_card_corrected_lines:
            kept.product_card_corrected_lines.append(line)
        kept.save(update_fields=fields)
        return kept


class _PageHandoff(Handoff):
    product_url: str
    page_text: str
    checked_text_digest: str


@dataclass(frozen=True)
class _Source:
    url: str
    text: str
    screenshot: str
    digest: str

    @classmethod
    def checked(cls, product: Product, text: str, screenshot: str) -> _Source:
        # Match the whole accepted page even when the input text given to the model is capped.
        digest = sha256(text.encode()).hexdigest()
        return cls(product.product_url, page.for_model(text), screenshot, digest)

    @classmethod
    def accepted(cls, product: Product) -> _Source:
        text = product.page_text_full
        if not text and not product.product_card_status:
            text = product.page_text
        return cls.checked(product, text, product.product_card_screenshot)


def _screenshot(product: Product, *, pasted: bool) -> str:
    # A screenshot kept from a failed link did not show the page the owner pasted.
    found = product.firecrawl.get("files", {}).get("screenshot")
    return found if not pasted and isinstance(found, str) else ""


def start(job: Job, checked_text: str, *, pasted: bool = False) -> None:
    """Start beside the rest of the read, without adopting facts until the page is kept."""
    product = job.product
    _submit(
        job,
        _Source.checked(product, checked_text, _screenshot(product, pasted=pasted)),
    )


def pending_fields(product: Product, *, pasted: bool) -> tuple[str, ...]:
    """Save the pending card inputs in the same write that accepts the page."""
    if _finished(product):
        return ()
    product.product_card_status = PENDING
    product.product_card_screenshot = _screenshot(product, pasted=pasted)
    return ("product_card_status", "product_card_screenshot")


def resume(job: Job) -> None:
    """Adopt the accepted page's recorded answer or start its read if none was recorded."""
    product = job.product
    if product.page_html_key and product.product_card_status == PENDING:
        _submit(job, _Source.accepted(product))


def resume_interrupted() -> None:
    """Resume cards whose accepted page was kept before the worker exited."""
    jobs = (
        Job.with_dropped.filter(
            product__product_card_status=PENDING, session__deleted_at__isnull=True
        )
        .exclude(product__page_html_key="")
        .select_related("product")
        .order_by("product_id", "number")
        .distinct("product_id")
    )
    for job in jobs.iterator():
        resume(job)


def _submit(job: Job, source: _Source) -> None:
    try:
        _reading.submit(copy_context().run, _write_in_background, job, source)
    except RuntimeError:
        # If the executor is shutting down, the accepted page stays pending for the next worker.
        logger.exception("Job %s: the Product card could not be queued", job.pk)


def _write_in_background(job: Job, source: _Source) -> None:
    try:
        closing_its_connection(_write, job, source)
    except Exception:
        # This task has no waiter. A database failure can't be recorded as a job notice.
        logger.exception("Job %s: the background Product card write stopped", job.pk)


def ensure(job: Job) -> None:
    """A scene needs the card now. Reuse an in-flight write or make the first attempt."""
    product = job.product
    if product.page_html_key and not _finished(product):
        _write(job, _Source.accepted(product))
        product.refresh_from_db(fields=["product_card_status", *_FACT_FIELDS])


def clear(product: Product) -> list[str]:
    """Clear facts of a discarded link together with the rest of that page's state."""
    product.product_name = product.brand = product.real_size = product.product_behaviour = ""
    product.real_size_estimated = False
    product.product_card_status = ""
    product.product_card_screenshot = ""
    product.product_card_corrected_lines = []
    return [
        "product_card_status",
        "product_card_screenshot",
        "product_card_corrected_lines",
        *_FACT_FIELDS,
    ]


def _write(job: Job, source: _Source) -> None:
    with job_locks.one_at_a_time(job_locks.PRODUCT_CARD_LOCK, str(job.product_id)):
        product = Product.objects.filter(pk=job.product_id, product_url=source.url).first()
        if product is None or _finished(product):
            return
        if product.page_html_key and _Source.accepted(product) != source:
            return
        try:
            card = _read(job, product, source)
        except Exception as error:
            # This call is optional. Even an unreadable screenshot or a stopped provider
            # leaves the rest of the page usable.
            _adopt(job, source, error)
        else:
            if card is None:
                return
            _adopt(job, source, card)


def _finished(product: Product) -> bool:
    return product.product_card_status in (READY, FAILED) or (
        not product.product_card_corrected_lines and card_of(product).has_facts
    )


def _read(job: Job, product: Product, source: _Source) -> ProductCard | None:
    handoff = _PageHandoff(
        product_url=source.url, page_text=source.text, checked_text_digest=source.digest
    )
    images = [Image(_SCREENSHOT_LABEL, source.screenshot)] if source.screenshot else []
    recorded = ModelCall.objects.filter(
        job__product=product,
        purpose=PURPOSE,
        handoff=handoff.model_dump(mode="json"),
        images=[{"label": image.label, "key": image.key} for image in images],
    ).last()
    if recorded:
        if recorded.outcome == ModelCall.Outcome.SUCCEEDED:
            return ProductCard.model_validate(recorded.output)
        raise ValueError(recorded.error)
    identity = json.dumps((source.url, source.digest, source.screenshot))
    attempted = sha256(identity.encode()).hexdigest()
    if attempted in product.product_card_attempts:
        raise ValueError("The worker stopped before the Product card's model answer was saved.")
    # Keep the attempt before sending it. A provider may charge even if the worker dies
    # before it can keep the receipt, so an interrupted attempt must not be sent again.
    with transaction.atomic():
        # Hiding a chat takes the same advisory lock as _write through commit. A row
        # lock on the session here would deadlock with notices that update the Product
        # before posting to chat.
        if (
            job.session_id is not None
            and not Session.objects.filter(pk=job.session_id, deleted_at__isnull=True).exists()
        ):
            return None
        product.product_card_attempts.append(attempted)
        product.save(update_fields=["product_card_attempts"])
    # This is the product's work even when a page tool starts it or a scene needs it first.
    with charged_to(None):
        return call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=handoff,
            output=ProductCard,
            images=images,
            pay_once=True,
            single_attempt=True,
        )


def _adopt(job: Job, source: _Source, read: ProductCard | Exception) -> None:
    """Only the source that actually became the page can settle this card."""
    with transaction.atomic():
        kept = Product.objects.select_for_update().filter(pk=job.product_id).first()
        if (
            kept is None
            or not kept.page_html_key
            or _finished(kept)
            or _Source.accepted(kept) != source
        ):
            return
        if isinstance(read, Exception):
            kept.product_card_status = FAILED
            kept.save(update_fields=["product_card_status"])
            detail = (
                "The checked page couldn't fill the remaining Product card lines."
                if kept.real_size
                else NO_KNOWN_SIZE
            )
            notices.post_notice(
                kept, notices.PRODUCT_CARD_FAILED, f"{detail} {read}", Message.Level.PROBLEM
            )
            return
        corrected = kept.product_card_corrected_lines
        fields = ["product_card_status"]
        for line, (field, limit) in _LINE_FIELDS.items():
            if line not in corrected:
                setattr(kept, field, getattr(read, line)[:limit])
                fields.append(field)
        if "real_size" not in corrected:
            kept.real_size_estimated = bool(read.real_size and read.estimated)
            fields.append("real_size_estimated")
        kept.product_card_status = READY
        kept.save(update_fields=fields)
