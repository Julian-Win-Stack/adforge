"""Write the four facts the ad shares across scenes, from the checked product page."""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass

from django.db import transaction
from pydantic import BaseModel, field_validator

from chat.messages import PASTE_ACCEPTED
from chat.models import Message
from gateway.gateway import call_model
from gateway.types import Handoff, Image

from . import job_locks, notices, page
from .models import Job
from .threads import closing_its_connection

logger = logging.getLogger(__name__)

PURPOSE = "write_product_card"
READY = "ready"
FAILED = "failed"
NO_KNOWN_SIZE = "The Product card couldn't be written. Scenes will be drawn without a known size."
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


class _PageHandoff(Handoff):
    product_url: str
    page_text: str


@dataclass(frozen=True)
class _Source:
    url: str
    text: str
    screenshot: str

    @classmethod
    def from_page(cls, job: Job, text: str, *, pasted: bool) -> _Source:
        return cls(
            job.product_url,
            page.for_model(text),
            "" if pasted else job.firecrawl.get("files", {}).get("screenshot", ""),
        )


def start(job: Job, checked_text: str, *, pasted: bool = False) -> None:
    """Start from the checked page beside the rest of the read."""
    source = _Source.from_page(job, checked_text, pasted=pasted)
    _reading.submit(copy_context().run, _write_in_background, job, source)


def _write_in_background(job: Job, source: _Source) -> None:
    try:
        closing_its_connection(_write, job, source)
    except Exception:
        # This task has no waiter. A database failure can't be recorded as a job notice.
        logger.exception("Job %s: the background Product card write stopped", job.pk)


def ensure(job: Job) -> None:
    """A scene needs the card now. Reuse an in-flight write or make the first attempt."""
    if job.product_card_status or card_of(job).has_facts:
        return
    text = job.page_text_full or job.page_text
    if text:
        pasted = (
            job.session_id is not None
            and Message.objects.filter(
                session_id=job.session_id, pasted_page=True, pasted_page_result=PASTE_ACCEPTED
            ).exists()
        )
        _write(job, _Source.from_page(job, text, pasted=pasted))
        job.refresh_from_db(fields=["product_card_status", *_FACT_FIELDS])


_FACT_FIELDS = ("product_name", "brand", "real_size", "real_size_estimated", "product_behaviour")


def clear(job: Job) -> list[str]:
    """Clear facts of a discarded link together with the rest of that page's state."""
    job.product_name = job.brand = job.real_size = job.product_behaviour = ""
    job.real_size_estimated = False
    job.product_card_status = ""
    return ["product_card_status", *_FACT_FIELDS]


def _write(job: Job, source: _Source) -> None:
    with job_locks.one_job_at_a_time(job_locks.PRODUCT_CARD_LOCK, job):
        current = Job.objects.filter(pk=job.pk, product_url=source.url).first()
        if current is None or current.product_card_status or card_of(current).has_facts:
            return
        try:
            card = call_model(
                job=current,
                purpose=PURPOSE,
                instructions=INSTRUCTIONS,
                handoff=_PageHandoff(product_url=source.url, page_text=source.text),
                output=ProductCard,
                images=[Image("Checked page screenshot", source.screenshot)]
                if source.screenshot
                else [],
                pay_once=True,
                single_attempt=True,
            )
        except Exception as error:
            # This call is optional. Even an unreadable screenshot or a stopped provider
            # leaves the rest of the page usable.
            _failed(current, source, error)
            return
        Job.objects.filter(pk=job.pk, product_url=source.url, product_card_status="").update(
            product_name=card.name[:200],
            brand=card.brand[:200],
            real_size=card.real_size[:300],
            real_size_estimated=bool(card.real_size and card.estimated),
            product_behaviour=card.behaviour,
            product_card_status=READY,
        )


def _failed(job: Job, source: _Source, error: Exception) -> None:
    logger.warning("Job %s: writing its Product card failed: %s", job.pk, error)
    with transaction.atomic():
        if Job.objects.filter(pk=job.pk, product_url=source.url, product_card_status="").update(
            product_card_status=FAILED
        ):
            notices.post_notice(
                job,
                notices.PRODUCT_CARD_FAILED,
                f"{NO_KNOWN_SIZE} {type(error).__name__}: {error}",
                Message.Level.PROBLEM,
            )
