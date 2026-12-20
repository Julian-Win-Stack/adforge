"""Optional work that runs after it is committed: the Product's page branding, and the smaller
copy of a video the shop owner sent. Also the nightly clean-up of old clip snapshots."""

import asyncio
import io
import logging
from collections import Counter
from datetime import datetime, timedelta
from functools import partial
from itertools import batched

from bs4 import BeautifulSoup
from celery import shared_task
from django.db import transaction
from django.utils import timezone
from kombu.exceptions import OperationalError
from PIL import Image
from playwright.async_api import Error as BrowserError

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message, Session
from gateway import gateway

from . import (
    branding_browser,
    clip_judge,
    notices,
    owner_video_shrink,
    page,
    page_branding,
    real_pictures,
)
from .models import Job, Product
from .page_source import SavedPageMissing, current_source

logger = logging.getLogger(__name__)

_LOGO_SIDE = 640
_STALE_BRANDING = timedelta(minutes=10)


@shared_task
def shrink_owner_video(session_id: str, key: str) -> None:
    """Store the video the shop owner sent at `key` as a smaller copy (spec #1612). A run lost
    with its worker leaves the original, which still works."""
    session = Session.objects.filter(pk=session_id).first()
    if session is not None and file_store.exists(key):
        owner_video_shrink.shrink(session, key)


def queue_page_branding(job: Job, page_key: str, charset: str | None) -> None:
    """Schedule the optional read only once the accepted page can be found by the worker."""
    queued_at = job.product.page_branding_queued_at
    assert queued_at is not None
    transaction.on_commit(
        partial(_dispatch_branding, str(job.pk), page_key, charset, queued_at.isoformat()),
        robust=True,
    )


def _dispatch_branding(job_id: str, page_key: str, charset: str | None, queued: str) -> None:
    if current_source() is not None:
        # A frozen source belongs to this process. A broker worker would use the live shop.
        keep_page_branding(job_id, page_key, charset, queued)
        return
    try:
        keep_page_branding.apply_async(args=(job_id, page_key, charset, queued), retry=False)
    except (OperationalError, OSError) as error:
        if (job := _job_for_page(job_id, page_key, datetime.fromisoformat(queued))) is not None:
            notices.post_notice(
                job,
                notices.PAGE_BRANDING_FAILED,
                f"Queueing page branding: {error}",
                Message.Level.PROBLEM,
            )


@shared_task
def recover_page_branding() -> None:
    """Try once more if dispatch or the worker was lost, and settle a second stalled attempt."""
    cutoff = timezone.now() - _STALE_BRANDING
    stale = Product.objects.filter(
        page_branding_queued_at__lt=cutoff, session__deleted_at__isnull=True
    )
    for product_id in stale.values_list("pk", flat=True):
        with transaction.atomic():
            product = (
                stale.select_for_update(skip_locked=True, of=("self",))
                .filter(pk=product_id)
                .first()
            )
            if product is None or product.page_branding_queued_at is None:
                continue
            job = product.jobs.order_by("number").first()
            if job is None:
                product.page_branding_queued_at = None
                product.save(update_fields=["page_branding_queued_at"])
                continue
            job.product = product
            key, queued = product.page_html_key, product.page_branding_queued_at
            if product.page_branding_retried:
                _finish(
                    job,
                    key,
                    queued,
                    None,
                    [],
                    [
                        (
                            notices.PAGE_BRANDING_FAILED,
                            "The second page-branding attempt did not finish.",
                        )
                    ],
                )
                continue
            product.page_branding_queued_at = timezone.now()
            product.page_branding_retried = True
            product.save(update_fields=["page_branding_queued_at", "page_branding_retried"])
            notices.post_notice(
                job,
                notices.PAGE_BRANDING_RECOVERED,
                "Page branding was still pending, so it was queued once more.",
                Message.Level.INFO,
            )
            queue_page_branding(job, key, None)


@shared_task(reject_on_worker_lost=True)
def keep_page_branding(job_id: str, page_key: str, charset: str | None, queued: str) -> None:
    """Keep optional branding for the exact page queued, even when the task is redelivered."""
    queued_at = datetime.fromisoformat(queued)
    job = _job_for_page(job_id, page_key, queued_at)
    if job is None:
        return
    new_notices: list[tuple[notices.Kind, str]] = []
    try:
        soup = BeautifulSoup(file_store.read(page_key), "html.parser", from_encoding=charset)
    except (OSError, ValueError, RecursionError) as error:
        _finish(job, page_key, queued_at, None, [], [(notices.PAGE_BRANDING_FAILED, str(error))])
        return
    urls = page_branding.logo_urls(soup, job.product.page_final_url)
    try:
        colours = page_branding.hex_colours(asyncio.run(branding_browser.applied_paint(soup)))
    except (
        BrowserError,
        OSError,
        OverflowError,
        RecursionError,
        TimeoutError,
        ValueError,
    ) as error:
        new_notices.append((notices.PAGE_BRANDING_FAILED, f"Reading brand colours: {error}"))
        colours = []
    logo: bytes | None = None
    if not urls:
        new_notices.append((notices.SHOP_LOGO_MISSING, "The accepted page shows no shop logo."))
    skipped = []
    for url in urls[: page_branding.MOST_LOGO_URLS]:
        try:
            downloaded = page.download(
                url, max_bytes=page_branding.MAX_LOGO_BYTES, what="shop logo"
            )
            content = downloaded.content
            if downloaded.content_type == "image/svg+xml":
                content = asyncio.run(branding_browser.svg_picture(content))
            logo, from_pixels = _logo_picture(content)
        except (
            OSError,
            ValueError,
            BrowserError,
            TimeoutError,
            Image.DecompressionBombError,
            page.PageUnreadable,
            OutsideServiceDown,
            SavedPageMissing,
        ) as error:
            skipped.append(str(error))
            continue
        colours = list(dict.fromkeys([*colours, *from_pixels]))[:3]
        break
    if skipped:
        new_notices.append((notices.PAGE_BRANDING_FAILED, "Shop logo: " + "; ".join(skipped)))
    _finish(job, page_key, queued_at, logo, colours, new_notices)


def _job_for_page(job_id: str, page_key: str, queued_at: datetime) -> Job | None:
    return (
        Job.with_dropped.select_related("product", "session")
        .filter(
            pk=job_id,
            product__page_html_key=page_key,
            product__page_branding_queued_at=queued_at,
            session__deleted_at__isnull=True,
        )
        .first()
    )


def _finish(
    job: Job,
    page_key: str,
    queued_at: datetime,
    logo: bytes | None,
    colours: list[str],
    warnings: list[tuple[notices.Kind, str]],
) -> None:
    with transaction.atomic():
        product = (
            Product.objects.select_for_update()
            .filter(pk=job.product_id, page_html_key=page_key, page_branding_queued_at=queued_at)
            .first()
        )
        if product is None:
            return
        if logo is not None:
            try:
                product.shop_logo = file_store.save(f"products/{product.pk}/shop-logo.png", logo)
            except OSError as error:
                warnings.append((notices.PAGE_BRANDING_FAILED, f"Saving the shop logo: {error}"))
        product.brand_colours = colours
        product.page_branding_queued_at = None
        product.save(update_fields=["shop_logo", "brand_colours", "page_branding_queued_at"])
        for kind, problem in warnings:
            level = Message.Level.PROBLEM if kind.failure else Message.Level.INFO
            notices.post_notice(job, kind, problem, level)


def _logo_picture(content: bytes) -> tuple[bytes, list[str]]:
    with Image.open(io.BytesIO(content)) as decoded:
        decoded.thumbnail((_LOGO_SIDE, _LOGO_SIDE), Image.Resampling.NEAREST)
        logo = decoded.convert("RGBA")
    if logo.getbbox() is None:
        raise ValueError("The logo has no visible pixels.")
    output = io.BytesIO()
    logo.save(output, "PNG")
    rgba = batched(logo.tobytes(), 4, strict=True)
    count = Counter((r, g, b) for r, g, b, a in rgba if a == 255)
    minimum = max(1, count.total() // 20)
    colours: list[tuple[int, int, int]] = []
    for rgb, pixels in count.most_common():
        if len(colours) == 3 or pixels < minimum:
            break
        if all(max(abs(a - b) for a, b in zip(rgb, other, strict=True)) >= 24 for other in colours):
            colours.append(rgb)
    return output.getvalue(), [f"#{r:02x}{g:02x}{b:02x}" for r, g, b in colours]


@shared_task
def delete_old_clip_snapshots() -> tuple[int, int]:
    """Delete the clip snapshots (`clip_judge.SNAPSHOT_NAMES`) last changed more than
    `clip_judge.SNAPSHOT_DAYS` ago, and nothing else; how many files and bytes went. Their
    readers cut them again from the clip. Run every night by beat."""
    count, size = file_store.delete_old(
        clip_judge.SNAPSHOT_NAMES, timezone.now() - timedelta(days=clip_judge.SNAPSHOT_DAYS)
    )
    logger.info("Deleted %d old clip snapshots, %.1f MB.", count, size / 1_000_000)
    return count, size


@shared_task
def delete_old_sent_pictures() -> tuple[int, int]:
    """Delete the pictures' copies kept as Bedrock requests carry them
    (`gateway.SENT_COPY_NAMES`) not used for `gateway.SENT_COPY_DAYS` days, and nothing else;
    how many files and bytes went. A chat opened again makes its copies again, with the same
    bytes. Run every night by beat."""
    count, size = file_store.delete_old(
        gateway.SENT_COPY_NAMES, timezone.now() - timedelta(days=gateway.SENT_COPY_DAYS)
    )
    logger.info("Deleted %d old sent picture copies, %.1f MB.", count, size / 1_000_000)
    return count, size


def prepare_real_pictures_later(job: Job) -> None:
    """Once committed, check the ad's real pictures in the background while the owner reads
    the plan card, so their answer finds the checks done."""
    transaction.on_commit(partial(_queue_real_pictures, str(job.pk)), robust=True)


def _queue_real_pictures(job_id: str) -> None:
    try:
        prepare_real_pictures.apply_async(args=(job_id,), retry=False)
    except (OperationalError, OSError) as error:
        logger.warning("Job %s: real-picture checks were not queued (%s)", job_id, error)
        job = Job.objects.filter(pk=job_id).first()
        if job is not None:
            notices.post_notice(
                job,
                notices.REAL_PICTURES_NOT_PREPARED,
                f"The real-picture checks were not queued ({error}). Until the checks run, "
                "the plan uses the photo details already saved.",
                Message.Level.PROBLEM,
            )


@shared_task
def prepare_real_pictures(job_id: str) -> None:
    job = Job.objects.select_related("product").filter(pk=job_id).first()
    if job is not None:
        # Charged to the ad, never to whatever step queued it.
        with gateway.charged_to(None):
            real_pictures.prepare(job, mark_people=True)
            real_pictures.prepare_customer_photos(job)
