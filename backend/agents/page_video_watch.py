"""The background part of reading a product page, after its text and photos are kept."""

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import partial
from time import monotonic, sleep
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import F, QuerySet
from django.utils import timezone

from chat.models import Attachment, Message, Session, StepLine
from gateway.catalog import SLOW_ANSWER_SECONDS
from jobs import notices, plan_checks, product_look, watcher
from jobs.job_locks import PAGE_VIDEO_WATCH_LOCK, one_at_a_time, try_one_at_a_time
from jobs.library import CUSTOMER_PHOTO_SOURCE, library_of, lock_picture_positions
from jobs.models import Job, PageVideoWatch
from jobs.notices import post_notice

from . import page_customer_photos, page_for_producer
from .models import SystemNote

logger = logging.getLogger(__name__)
WATCHING = "The page's videos are still being watched. Their notes and pictures will follow."
READ_THE_WATCH = (
    "the page videos finished while you were planning. Use their notes and pictures from this "
    "turn to update the plan, then write it again."
)
_WAIT_FOR_PLAN_SECONDS = SLOW_ANSWER_SECONDS["watch_video"]
_POLL_SECONDS = 0.5
_ACTIVE = [PageVideoWatch.Status.QUEUED, PageVideoWatch.Status.RUNNING]


def prepare(job: Job, players: Sequence[dict[str, Any]], *, page_url: str) -> None:
    """Record the work in the transaction that accepts the page."""
    if players:
        watch = PageVideoWatch.objects.create(
            product_id=job.product_id,
            job=job,
            page_url=page_url,
            page_key=job.product.page_html_key,
            players=list(players),
        )
        _submit_if_ready(watch)


@contextmanager
def resetting_page(job: Job, *, replace_gallery: bool) -> Iterator[None]:
    """Retire the watch and evidence in the transaction that clears or replaces its page."""
    with one_at_a_time(PAGE_VIDEO_WATCH_LOCK, str(job.product_id)), transaction.atomic():
        PageVideoWatch.objects.filter(product_id=job.product_id).delete()
        _retire_notes(job)
        product = lock_picture_positions(job.product_id)
        page_customer_photos.retire(job, replace_gallery=replace_gallery)
        product.library.filter(source__came_from=CUSTOMER_PHOTO_SOURCE).delete()
        product.photos.filter(from_customer=True).delete()
        if replace_gallery:
            # Keep uploads. Only the old link's videos and pictures are being replaced.
            videos = job.product.videos.all()
            if job.product.session_id is not None:
                owner_uploads = Attachment.objects.filter(
                    message__session_id=job.product.session_id,
                    message__role=Message.Role.USER,
                    kind=Attachment.Kind.VIDEO,
                ).values("file")
                videos = videos.exclude(file__in=owner_uploads)
            job.product.library.filter(
                source__came_from="look_frame",
                source__video__in=list(videos.values_list("position", flat=True)),
            ).delete()
            videos.delete()
        yield


def _retire_notes(job: Job) -> None:
    if job.product.session_id is not None:
        SystemNote.objects.filter(
            session_id=job.product.session_id, kind=SystemNote.Kind.PAGE_VIDEOS
        ).delete()


def accepted_watches() -> QuerySet[PageVideoWatch]:
    """The watches whose saved input still belongs to the accepted page."""
    return PageVideoWatch.objects.exclude(page_key="").filter(
        page_key=F("product__page_html_key"), product__session__deleted_at__isnull=True
    )


def resume(job: Job, *, retry_failed: bool = False) -> bool:
    """Send pending work again. Report if this read retried a watch that stopped."""
    watch = accepted_watches().filter(product_id=job.product_id).first()
    if watch is None:
        return False
    return _resume(watch, retry_failed=retry_failed)


def _resume(watch: PageVideoWatch, *, retry_failed: bool) -> bool:
    retried = (
        retry_failed
        and watch.status == PageVideoWatch.Status.FAILED
        and bool(
            PageVideoWatch.objects.filter(pk=watch.pk, status=watch.status).update(
                status=PageVideoWatch.Status.QUEUED, seen_at=timezone.now()
            )
        )
    )
    if retried:
        watch.status = PageVideoWatch.Status.QUEUED
    _submit_if_ready(watch)
    return retried


def in_progress(job: Job) -> bool:
    return accepted_watches().filter(product_id=job.product_id, status__in=_ACTIVE).exists()


def resume_for_session(session: Session) -> None:
    """Resume a queued watch or handle the result of one that finished during the pause."""
    for watch in accepted_watches().filter(product__session=session):
        if watch.status in _ACTIVE:
            _submit_if_ready(watch)
        else:
            transaction.on_commit(partial(_after_watch, watch.job), robust=True)


def _submit_if_ready(watch: PageVideoWatch) -> None:
    if watch.status == PageVideoWatch.Status.QUEUED:
        transaction.on_commit(lambda: _submit(watch))


def _submit(watch: PageVideoWatch) -> None:
    from .tasks import run_page_video_watch

    try:
        run_page_video_watch.delay(watch.pk)
    except Exception as error:
        logger.exception("Couldn't send page video watch %s to the worker", watch.pk)
        post_notice(
            watch.job,
            notices.PAGE_VIDEO,
            f"The page video watch couldn't be queued ({error}). It can be sent again.",
            Message.Level.PROBLEM,
        )


def run(watch_id: int) -> None:
    """Claim one accepted page's watch and keep its results without waking the Producer."""
    from .tasks import _beating

    queued = PageVideoWatch.objects.filter(pk=watch_id).only("product_id").first()
    if queued is None:
        return
    with try_one_at_a_time(PAGE_VIDEO_WATCH_LOCK, str(queued.product_id)) as owned:
        if not owned or (watch := _claim(watch_id)) is None:
            return
        living = PageVideoWatch.objects.filter(pk=watch.pk, status=PageVideoWatch.Status.RUNNING)
        try:
            with _beating(
                settings.STEP_HEARTBEAT_SECONDS,
                lambda: living.update(seen_at=timezone.now()),
                f"Page video watch {watch.pk}",
            ):
                told = watcher.watch_page_videos(
                    watch.job,
                    watch.product.page_text,
                    watch.players,
                    page_url=watch.page_url,
                    watch=watch,
                )
                _finished(watch, told)
        except Exception as error:
            logger.exception("Page video watch %s couldn't finish", watch.pk)
            _failed(watch, str(error))


def _claim(watch_id: int) -> PageVideoWatch | None:
    from .tasks import another_session_is_busy, hold_one_at_a_time_lock

    with transaction.atomic():
        hold_one_at_a_time_lock()
        queued = accepted_watches().filter(pk=watch_id, status=PageVideoWatch.Status.QUEUED)
        watch = queued.select_related("job", "product").first()
        if watch is None:
            return None
        if watch.product.session_id is not None:
            # Pause uses the same row lock: either it holds before we start, or the worker
            # has taken the watch and will finish it.
            session = Session.objects.select_for_update().get(pk=watch.product.session_id)
            if (
                session.deleted_at is not None
                or session.paused_at is not None
                or another_session_is_busy(session)
            ):
                return None
        queued.update(status=PageVideoWatch.Status.RUNNING, seen_at=timezone.now())
        return watch


def _finished(watch: PageVideoWatch, told: list[str]) -> None:
    words, pictures = page_for_producer.page_video_view(watch.job)
    with transaction.atomic():
        lines = ["Finished watching the page's videos.", *told, *words]
        if _missing_product_photo(watch.job):
            lines.append(page_for_producer.NO_PRODUCT_PHOTO_FACT)
        note = None
        if watch.product.session_id is not None:
            note = SystemNote.objects.create(
                session_id=watch.product.session_id,
                kind=SystemNote.Kind.PAGE_VIDEOS,
                text="\n".join(lines),
                pictures=[{"label": image.label, "key": image.key} for image in pictures],
            )
        unfinished = (
            watch.job.product.videos.exclude(source_url="")
            .exclude(file="")
            .filter(watched__isnull=True, thrown_out="")
            .exists()
        )
        watch.status = (
            PageVideoWatch.Status.FAILED if unfinished else PageVideoWatch.Status.FINISHED
        )
        watch.evidence = note if words or pictures else None
        watch.save(update_fields=["status", "evidence"])
        transaction.on_commit(lambda: _after_watch(watch.job), robust=True)


def _failed(watch: PageVideoWatch, reason: str) -> None:
    with transaction.atomic():
        watch.status = PageVideoWatch.Status.FAILED
        watch.save(update_fields=["status"])
        StepLine.objects.filter(page_video_watch=watch).delete()
        post_notice(
            watch.job,
            notices.PAGE_VIDEO,
            f"The page video watch stopped before it finished. {reason}",
            Message.Level.PROBLEM,
        )
        text = (
            "The page video watch stopped. Plan with the material already kept. "
            "Read the same page again if its videos still need watching."
        )
        if _missing_product_photo(watch.job):
            text += "\n" + page_for_producer.NO_PRODUCT_PHOTO_FACT
        if watch.product.session_id is not None:
            SystemNote.objects.create(
                session_id=watch.product.session_id,
                kind=SystemNote.Kind.PAGE_VIDEOS,
                text=text,
            )
        transaction.on_commit(lambda: _after_watch(watch.job), robust=True)


def _missing_product_photo(job: Job) -> bool:
    """Whether neither the page nor its videos gave a usable picture."""
    return not job.product.photos.filter(
        from_video=None, from_customer=False
    ).exists() and not plan_checks.usable_shop_photos(library_of(job))


def _after_watch(job: Job) -> None:
    if (
        job.session_id is not None
        and Session.objects.filter(pk=job.session_id, paused_at__isnull=False).exists()
    ):
        return
    if _missing_product_photo(job):
        notices.post_once(job, notices.NO_PRODUCT_PHOTO, page_for_producer.NO_PRODUCT_PHOTO_OWNER)
    product_look.start(job)


def recover(*, worker_started: bool = False) -> None:
    """Fail abandoned watches and send pending work if its original task was lost."""
    cut_off = timezone.now() - timedelta(seconds=settings.STEP_FAILED_AFTER_SECONDS)
    active = PageVideoWatch.objects.filter(
        status__in=_ACTIVE, product__session__deleted_at__isnull=True
    )
    if not worker_started:
        active = active.filter(seen_at__lt=cut_off)
    for candidate in active.only("product_id").iterator():
        with try_one_at_a_time(PAGE_VIDEO_WATCH_LOCK, str(candidate.product_id)) as owned:
            if not owned:
                continue
            watch = active.select_related("job", "product").filter(pk=candidate.pk).first()
            if watch is None:
                continue
            if not watch.page_key or watch.page_key != watch.product.page_html_key:
                with transaction.atomic():
                    watch.delete()
                    _retire_notes(watch.job)
                continue
            if watch.status == PageVideoWatch.Status.RUNNING:
                _failed(watch, "The worker was stopped while it was watching.")
                continue
            session_id = watch.product.session_id
            if (
                session_id is not None
                and Session.objects.filter(pk=session_id, paused_at__isnull=False).exists()
            ):
                continue
            PageVideoWatch.objects.filter(pk=watch.pk).update(seen_at=timezone.now())
        _submit_if_ready(watch)


def wait_for_watch(job: Job) -> PageVideoWatch | None:
    """Wait for page evidence at planning time, for at most one watcher's answer limit."""
    pending = accepted_watches().filter(product_id=job.product_id)
    deadline = monotonic() + _WAIT_FOR_PLAN_SECONDS
    watch = pending.first()
    while watch is not None and watch.status in _ACTIVE:
        remaining = deadline - monotonic()
        if remaining <= 0:
            post_notice(
                job,
                notices.PAGE_VIDEO,
                "The plan waited for the page video watch as long as it could. "
                "Planning continues with the material already kept.",
                Message.Level.PROBLEM,
            )
            return None
        sleep(min(remaining, _POLL_SECONDS))
        watch = pending.first()
    return watch


def plan_needs_new_video_evidence(job: Job, proposed_at: datetime) -> bool:
    """A plan form proposed before the completed evidence was read needs a fresh proposal."""
    watch = wait_for_watch(job)
    note = watch.evidence if watch is not None else None
    return note is not None and (note.read_at is None or note.read_at > proposed_at)
