"""Show the newest running operation on the chat's status line."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from adforge import monitoring
from chat.models import Message, Session, StepLine

from . import notices
from .models import Job, PageVideoWatch, Scene, SceneStep

logger = logging.getLogger(__name__)

MAKING_STARTING_PICTURE = "making the starting picture"
CHECKING_PICTURE = "checking the picture"
FETCHING_PAGE = "Fetching the page"
COMPARING_PRODUCT_PAGES = "Comparing the product pages"
READING_AND_PICKING = "Reading text and picking photos"
NOTING_PHOTOS = "Noting the photos"
WATCHING_PAGE_VIDEOS = "Watching the page's videos"
WRITING_IDEAS = "Writing the ideas"
MAKING_PERSON = "Making the person"
MAKING_PLACE = "making the place"
MAKING_MUSIC = "Making the music"
JOINING_AD = "Joining the ad"
MAX_DISPLAY_LENGTH = 120


_producer_copy: ContextVar[UUID | None] = ContextVar("step_line_producer_copy", default=None)


def producer_claim() -> UUID | None:
    """The active worker's claim, even when the Session instance predates that claim."""
    return _producer_copy.get()


@contextmanager
def for_producer(copy: UUID) -> Iterator[None]:
    """Give the Producer's Step lines the same lifetime as its claim on the session."""
    token = _producer_copy.set(copy)
    try:
        yield
    finally:
        _producer_copy.reset(token)


@contextmanager
def showing(
    scope: Job | Session | None,
    action: str,
    *,
    scene_step: SceneStep | None = None,
    scene: Scene | None = None,
    detail: str = "",
    page_video_watch: PageVideoWatch | None = None,
) -> Iterator[None]:
    """Give this operation its own line for as long as it runs."""
    if scope is None or (isinstance(scope, Job) and scope.session_id is None):
        yield
        return

    if scene_step is not None:
        # Phases in one scene claim run in order. Hide a leftover row even if the
        # previous phase could neither deactivate nor delete it.
        try:
            with transaction.atomic():
                StepLine.objects.filter(
                    scene_step=scene_step, scene_taken_at=scene_step.taken_at, active=True
                ).update(active=False)
        except Exception as error:
            _failed(scope, action, "replace", error)

    line = None
    try:
        # Keep a failed write from poisoning the caller's surrounding transaction.
        with transaction.atomic():
            line = StepLine.objects.create(
                job=scope if isinstance(scope, Job) else None,
                session=scope if isinstance(scope, Session) else None,
                action=" ".join(detail.split()) or action,
                scene=scene,
                scene_step=scene_step,
                page_video_watch=page_video_watch,
                scene_taken_at=scene_step.taken_at if scene_step is not None else None,
                producer_copy=(
                    _producer_copy.get()
                    if scene_step is None and page_video_watch is None
                    else None
                ),
            )
    except Exception as error:
        _failed(scope, action, "record", error)

    try:
        yield
    finally:
        if line is not None:
            _clear(scope, line)


@dataclass(frozen=True)
class StepLineText:
    place: str
    action: str
    legacy: str


def current(session: Session) -> StepLineText | None:
    """The newest line still owned by a running operation, with its place and action."""
    now = timezone.now()
    alive_since = now - timedelta(seconds=settings.PRODUCER_DEAD_AFTER_SECONDS)
    video_alive_since = now - timedelta(seconds=settings.STEP_DEAD_AFTER_SECONDS)
    # The first reply is part of a longer turn. Its status spans the photo work and the
    # Producer's own model call, including the gaps between individual operations.
    if (
        session.producer_running
        and session.paused_at is None
        and session.producer_beat_at is not None
        and session.producer_beat_at >= alive_since
        and _in_first_turn(session)
    ):
        return StepLineText(place="", action=WRITING_IDEAS, legacy=WRITING_IDEAS)
    latest = (
        StepLine.objects.filter(Q(session=session) | Q(job__session=session), active=True)
        .filter(
            Q(producer_copy__isnull=True)
            | Q(
                producer_copy=F("session__producer_copy"),
                session__producer_running=True,
                session__producer_beat_at__gte=alive_since,
            )
            | Q(
                producer_copy=F("job__session__producer_copy"),
                job__session__producer_running=True,
                job__session__producer_beat_at__gte=alive_since,
            )
        )
        .filter(
            Q(scene_step__isnull=True)
            | Q(
                scene_step__status=SceneStep.Status.RUNNING,
                scene_step__taken_at=F("scene_taken_at"),
            )
        )
        .filter(
            Q(page_video_watch__isnull=True)
            | Q(
                page_video_watch__status=PageVideoWatch.Status.RUNNING,
                page_video_watch__seen_at__gte=video_alive_since,
                page_video_watch__page_key=F("page_video_watch__product__page_html_key"),
                page_video_watch__product__session=session,
            )
        )
        .exclude(page_video_watch__page_key="")
        # A dropped ad's work still finishing is saved without a sound.
        .exclude(job__dropped_at__isnull=False)
        .order_by("-started_at", "-id")
        .values_list(
            "action", Coalesce("scene_step__scene__number", "scene__number"), "job__number"
        )
        .first()
    )
    if latest is None:
        return None
    action, scene_number, ad_number = latest
    place = ""
    display_action = legacy = action[:1].upper() + action[1:]
    if ad_number is not None and session.jobs.exclude(number=ad_number).exists():
        if scene_number is not None:
            place = f"Ad {ad_number} · scene {scene_number}"
            legacy = f"{place}: {action}"
        elif action == JOINING_AD:
            display_action = legacy = f"Joining ad {ad_number}"
        else:
            place = f"Ad {ad_number}"
            legacy = f"{place} · {action[:1].lower()}{action[1:]}"
    elif scene_number is not None:
        place = f"Scene {scene_number}"
        legacy = f"{place}: {action}"
    return StepLineText(place=place, action=_shorten(display_action), legacy=_shorten(legacy))


def _in_first_turn(session: Session) -> bool:
    """From the first reply until the Producer's next answer, Ideas card or picked ad.

    A chat started from the owner's own idea never gets an Ideas card, so the Producer's
    next answer, or an ad picked without one, has to end the first turn too, or every
    later turn would claim it."""
    first = session.messages.filter(first_reply=True).values_list("seq", flat=True).first()
    if (
        first is None
        or session.messages.filter(plan_card__isnull=False).exists()
        or session.jobs.filter(picked_at__isnull=False).exists()
    ):
        return False
    return not session.messages.filter(
        role=Message.Role.AGENT, first_reply=False, seq__gt=first
    ).exists()


def _shorten(text: str) -> str:
    if len(text) > MAX_DISPLAY_LENGTH:
        return text[: MAX_DISPLAY_LENGTH - 1].rstrip() + "…"
    return text


def clear_abandoned_chat_lines() -> None:
    """Remove chat work that stopped with the previous worker."""
    try:
        with transaction.atomic():
            abandoned = list(
                StepLine.objects.filter(
                    session__isnull=False, page_video_watch__isnull=True
                ).select_related("session")
            )
    except Exception as error:
        monitoring.failed(
            notices.STEP_LINE_FAILED.name,
            f"Could not find chat step lines left by the previous worker: {error}",
        )
        return
    for line in abandoned:
        if line.session is not None:
            _clear(line.session, line)


def _clear(scope: Job | Session, line: StepLine) -> None:
    # Hiding the line and reclaiming its row have separate commits. A failed
    # delete must not make a completed phase eligible for the bubble again.
    try:
        with transaction.atomic():
            StepLine.objects.filter(pk=line.pk).update(active=False)
    except Exception as error:
        _failed(scope, line.action, "hide", error)
    try:
        with transaction.atomic():
            line.delete()
    except Exception as error:
        _failed(scope, line.action, "clear", error)


def _failed(scope: Job | Session, action: str, operation: str, error: Exception) -> None:
    text = f"Could not {operation} the step line for {action}: {error}"
    try:
        if isinstance(scope, Job):
            notices.post_notice(scope, notices.STEP_LINE_FAILED, text, Message.Level.PROBLEM)
        else:
            notices.record(scope, notices.STEP_LINE_FAILED, text, Message.Level.PROBLEM)
    except Exception:
        logger.exception("Could not record the step line failure for %s", scope)
