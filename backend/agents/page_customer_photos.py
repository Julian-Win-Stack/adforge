"""Read the accepted page's own customer photos beside the first Ideas card."""

import logging
from collections.abc import Sequence
from datetime import timedelta
from functools import partial
from time import monotonic, sleep

from django.conf import settings
from django.db import transaction
from django.db.models import F, QuerySet
from django.utils import timezone

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import charged_to
from jobs import customer_photo_screen, library_items, notices, page
from jobs.models import Job, PageCustomerPhotoRun
from jobs.photo_urls import customer_full_size

logger = logging.getLogger(__name__)
STATUS = PageCustomerPhotoRun.Status
ACTIVE = (STATUS.QUEUED, STATUS.RUNNING)
PLAN_WAIT_SECONDS = 20
POLL_SECONDS = 0.5
UNKNOWN_PRODUCT_NAME = "the product on this page"


def prepare(job: Job, urls: Sequence[str], *, product_name: str) -> None:
    """Record the work inside the transaction accepting the page, then queue after commit."""
    if not settings.CUSTOMER_PHOTOS or not urls:
        return
    photo_run, new = PageCustomerPhotoRun.objects.get_or_create(
        product_id=job.product_id,
        defaults={
            "job": job,
            "page_key": job.product.page_html_key,
            "product_name": product_name or UNKNOWN_PRODUCT_NAME,
            "urls": list(urls),
        },
    )
    if new:
        _queue(photo_run)


def _accepted_runs() -> QuerySet[PageCustomerPhotoRun]:
    return PageCustomerPhotoRun.objects.exclude(page_key="").filter(
        page_key=F("product__page_html_key"), product__session__deleted_at__isnull=True
    )


def resume(job: Job) -> None:
    """Send the still-queued work again when an accepted page is read again."""
    if settings.CUSTOMER_PHOTOS and (
        pending := _accepted_runs().filter(product_id=job.product_id, status=STATUS.QUEUED).first()
    ):
        _queue(pending)


def _queue(photo_run: PageCustomerPhotoRun) -> None:
    transaction.on_commit(partial(_submit, photo_run), robust=True)


def _submit(photo_run: PageCustomerPhotoRun) -> None:
    from .tasks import run_page_customer_photos

    try:
        run_page_customer_photos.apply_async(args=(photo_run.pk,), retry=False)
    except Exception as error:
        logger.exception("Couldn't queue customer photo run %s", photo_run.pk)
        notices.post_notice(
            photo_run.job,
            notices.CUSTOMER_PHOTOS_NOT_QUEUED,
            f"The customer photos could not be queued ({error}). They can be queued again.",
            Message.Level.PROBLEM,
        )


def _download(job: Job, urls: Sequence[str]) -> list[customer_photo_screen.CustomerPhoto]:
    files = []
    for url in urls:
        try:
            found = page.download(
                customer_full_size(url), max_bytes=page.MAX_PHOTO_BYTES, what="customer photo"
            )
        except (OutsideServiceDown, page.PageUnreadable) as error:
            notices.post_notice(
                job,
                notices.CUSTOMER_PHOTO_UNREADABLE,
                f"The customer photo at {url} was left out because it could not be read ({error}).",
                Message.Level.INFO,
            )
        else:
            files.append(customer_photo_screen.CustomerPhoto(url, found.content))
    return files


def _read(
    photo_run: PageCustomerPhotoRun, owned: QuerySet[PageCustomerPhotoRun]
) -> tuple[int, int, int]:
    job = photo_run.job
    shop_files = list(
        job.product.photos.filter(from_video=None, from_customer=False)
        .exclude(source_url="")
        .order_by("position")
        .values_list("file", flat=True)[:3]
    )
    limit = customer_photo_screen.MAX_LOOKS
    if len(photo_run.urls) > limit:
        notices.post_notice(
            job,
            notices.CUSTOMER_PHOTOS_OVER_LIMIT,
            f"The page listed {len(photo_run.urls)} customer photos. Only the first {limit} "
            "were considered.",
            Message.Level.INFO,
        )
    if not shop_files:
        notices.post_notice(
            job,
            notices.CUSTOMER_PHOTO_SCREEN_DROPS,
            f"The {len(photo_run.urls)} customer photos were left out because there were no "
            "shop photos for comparison.",
            Message.Level.INFO,
        )
        return 0, 0, 0
    files = _download(job, photo_run.urls[:limit])
    if not owned.exists():
        return 0, 0, 0
    result = customer_photo_screen.screen(job, photo_run.product_name, shop_files, files)
    kept = 0
    for photo in result.photos:
        if not owned.exists():
            break
        if library_items.add_customer_photo(job, photo.file, photo.source_url) is not None:
            kept += 1
    return result.looked_at, result.passed, kept


def run(run_id: int) -> None:
    """Claim one accepted page's work, with no database lock during file or model requests."""
    from .tasks import _beating

    if not settings.CUSTOMER_PHOTOS:
        return
    taken_at = timezone.now()
    queued = PageCustomerPhotoRun.objects.filter(pk=run_id, status=STATUS.QUEUED)
    if not queued.update(status=STATUS.RUNNING, taken_at=taken_at, seen_at=taken_at):
        return
    owned = PageCustomerPhotoRun.objects.filter(pk=run_id, status=STATUS.RUNNING, taken_at=taken_at)
    photo_run = (
        _accepted_runs().filter(pk=run_id, taken_at=taken_at).select_related("job__product").first()
    )
    if photo_run is None:
        return
    try:
        with (
            _beating(
                settings.STEP_HEARTBEAT_SECONDS,
                lambda: owned.update(seen_at=timezone.now()),
                f"Customer photo run {run_id}",
            ),
            charged_to(None),
        ):
            looked, passed, kept = _read(photo_run, owned)
        with transaction.atomic():
            if owned.update(status=STATUS.DONE, seen_at=timezone.now()):
                notices.post_notice(
                    photo_run.job,
                    notices.CUSTOMER_PHOTOS_READ,
                    f"Customer photos on the page: {len(photo_run.urls)}. Looked at: {looked}. "
                    f"Passed: {passed}. Kept: {kept}.",
                    Message.Level.INFO,
                )
    except Exception as error:
        logger.exception("Customer photo run %s failed", run_id)
        with transaction.atomic():
            if owned.update(status=STATUS.FAILED, seen_at=timezone.now()):
                notices.post_notice(
                    photo_run.job,
                    notices.CUSTOMER_PHOTOS_FAILED,
                    f"The customer photos could not be read ({error}).",
                    Message.Level.PROBLEM,
                )


def recover(*, worker_started: bool = False) -> None:
    """Requeue work left behind, reusing the saved per-photo looks on a restarted worker."""
    if not settings.CUSTOMER_PHOTOS:
        return
    pending = _accepted_runs()
    if worker_started:
        pending = pending.filter(status__in=ACTIVE)
    else:
        # A lost delivery can be resent. Only a worker restart can take a running claim.
        cut_off = timezone.now() - timedelta(seconds=settings.STEP_FAILED_AFTER_SECONDS)
        pending = pending.filter(status=STATUS.QUEUED, seen_at__lt=cut_off)
    for photo_run in pending.select_related("job").iterator():
        matching = PageCustomerPhotoRun.objects.filter(
            pk=photo_run.pk, status=photo_run.status, seen_at=photo_run.seen_at
        )
        if matching.update(status=STATUS.QUEUED, taken_at=None, seen_at=timezone.now()):
            _queue(photo_run)


def wait_for_run(job: Job) -> None:
    """Give a pending run at most twenty seconds when the Producer writes a plan."""
    if not settings.CUSTOMER_PHOTOS:
        return
    pending = _accepted_runs().filter(product_id=job.product_id, status__in=ACTIVE)
    deadline = monotonic() + PLAN_WAIT_SECONDS
    while pending.exists():
        left = deadline - monotonic()
        if left <= 0:
            notices.post_notice(
                job,
                notices.CUSTOMER_PHOTOS_WAIT_EXPIRED,
                "The plan waited for customer photos and continued with the pictures already kept.",
                Message.Level.INFO,
            )
            return
        sleep(min(left, POLL_SECONDS))
