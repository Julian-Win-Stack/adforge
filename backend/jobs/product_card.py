"""Write the four facts the ad shares across scenes, from the checked product page."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from hashlib import sha256

from django.db import transaction
from pydantic import BaseModel, field_validator

from chat.models import Message
from gateway.gateway import call_model, charged_to
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import job_locks, notices, page
from .models import Job
from .threads import closing_its_connection

logger = logging.getLogger(__name__)

PURPOSE = "write_product_card"
PENDING = "pending"
READY = "ready"
FAILED = "failed"
NO_KNOWN_SIZE = "The Product card couldn't be written. Scenes will be drawn without a known size."
_SCREENSHOT_LABEL = "Checked page screenshot"
_FACT_FIELDS = ("product_name", "brand", "real_size", "real_size_estimated", "product_behaviour")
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


def card_of(job: Job) -> ProductCard:
    """The saved Product card, including facts already kept by earlier planners."""
    return ProductCard(
        name=job.product_name,
        brand=job.brand,
        real_size=job.real_size,
        estimated=job.real_size_estimated,
        behaviour=job.product_behaviour,
    )


def for_producer(job: Job) -> str:
    """Give the Producer the current accepted card, or the reason its size is absent."""
    if job.product_card_status == FAILED:
        return NO_KNOWN_SIZE
    card = card_of(job)
    if not card.has_facts:
        return ""
    facts = (
        ("Name", card.name),
        ("Brand", card.brand),
        ("Real size", card.size_words),
        ("Physical behaviour", card.behaviour),
    )
    return "\n".join(("Product card:", *(f"{label}: {value}" for label, value in facts if value)))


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
    def checked(cls, job: Job, text: str, screenshot: str) -> _Source:
        # Match the whole accepted page even when the input text given to the model is capped.
        digest = sha256(text.encode()).hexdigest()
        return cls(job.product_url, page.for_model(text), screenshot, digest)

    @classmethod
    def accepted(cls, job: Job) -> _Source:
        text = job.page_text_full
        if not text and not job.product_card_status:
            text = job.page_text
        return cls.checked(job, text, job.product_card_screenshot)


def _screenshot(job: Job, *, pasted: bool) -> str:
    # A screenshot kept from a failed link did not show the page the owner pasted.
    found = job.firecrawl.get("files", {}).get("screenshot")
    return found if not pasted and isinstance(found, str) else ""


def start(job: Job, checked_text: str, *, pasted: bool = False) -> None:
    """Start beside the rest of the read, without adopting facts until the page is kept."""
    _submit(
        job,
        _Source.checked(job, checked_text, _screenshot(job, pasted=pasted)),
    )


def pending_fields(job: Job, *, pasted: bool) -> tuple[str, ...]:
    """Save the pending card inputs in the same write that accepts the page."""
    if job.product_card_status in (READY, FAILED) or card_of(job).has_facts:
        return ()
    job.product_card_status = PENDING
    job.product_card_screenshot = _screenshot(job, pasted=pasted)
    return ("product_card_status", "product_card_screenshot")


def resume(job: Job) -> None:
    """Adopt the accepted page's recorded answer or start its read if none was recorded."""
    if job.page_html_key and job.product_card_status == PENDING:
        _submit(job, _Source.accepted(job))


def resume_interrupted() -> None:
    """Resume cards whose accepted page was kept before the worker exited."""
    for job in Job.objects.filter(product_card_status=PENDING).exclude(page_html_key="").iterator():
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
    if job.page_html_key and not _finished(job):
        _write(job, _Source.accepted(job))
        job.refresh_from_db(fields=["product_card_status", *_FACT_FIELDS])


def clear(job: Job) -> list[str]:
    """Clear facts of a discarded link together with the rest of that page's state."""
    job.product_name = job.brand = job.real_size = job.product_behaviour = ""
    job.real_size_estimated = False
    job.product_card_status = ""
    job.product_card_screenshot = ""
    return ["product_card_status", "product_card_screenshot", *_FACT_FIELDS]


def _write(job: Job, source: _Source) -> None:
    with job_locks.one_job_at_a_time(job_locks.PRODUCT_CARD_LOCK, job):
        current = Job.objects.filter(pk=job.pk, product_url=source.url).first()
        if current is None or _finished(current):
            return
        if current.page_html_key and _Source.accepted(current) != source:
            return
        try:
            card = _read(current, source)
        except Exception as error:
            # This call is optional. Even an unreadable screenshot or a stopped provider
            # leaves the rest of the page usable.
            _adopt(current, source, error)
        else:
            _adopt(current, source, card)


def _finished(job: Job) -> bool:
    return job.product_card_status in (READY, FAILED) or card_of(job).has_facts


def _read(job: Job, source: _Source) -> ProductCard:
    handoff = _PageHandoff(
        product_url=source.url, page_text=source.text, checked_text_digest=source.digest
    )
    images = [Image(_SCREENSHOT_LABEL, source.screenshot)] if source.screenshot else []
    recorded = job.model_calls.filter(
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
    if attempted in job.product_card_attempts:
        raise ValueError("The worker stopped before the Product card's model answer was saved.")
    # Keep the attempt before sending it. A provider may charge even if the worker dies
    # before it can keep the receipt, so an interrupted attempt must not be sent again.
    job.product_card_attempts.append(attempted)
    job.save(update_fields=["product_card_attempts"])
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
        kept = Job.objects.select_for_update().filter(pk=job.pk).first()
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
            notices.post_notice(
                kept, notices.PRODUCT_CARD_FAILED, f"{NO_KNOWN_SIZE} {read}", Message.Level.PROBLEM
            )
            return
        kept.product_name = read.name[:200]
        kept.brand = read.brand[:200]
        kept.real_size = read.real_size[:300]
        kept.real_size_estimated = bool(read.real_size and read.estimated)
        kept.product_behaviour = read.behaviour
        kept.product_card_status = READY
        kept.save(update_fields=["product_card_status", *_FACT_FIELDS])
