"""Show the newest running operation in the waiting bubble."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from chat.models import Message, Session, StepLine

from . import notices
from .models import Job, Scene, SceneStep

logger = logging.getLogger(__name__)

MAKING_STARTING_PICTURE = "making the starting picture"
CHECKING_PICTURE = "checking the picture"
MAKING_PERSON = "Making the person"
MAKING_PLACE = "making the place"
MAKING_MUSIC = "Making the music"
JOINING_AD = "Joining the ad"
MAX_DISPLAY_LENGTH = 120


_producer_copy: ContextVar[UUID | None] = ContextVar("step_line_producer_copy", default=None)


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
    job: Job,
    action: str,
    *,
    scene_step: SceneStep | None = None,
    scene: Scene | None = None,
    detail: str = "",
) -> Iterator[None]:
    """Give this operation its own line for as long as it runs."""
    if job.session_id is None:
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
            _failed(job, action, "replace", error)

    line = None
    try:
        # Keep a failed write from poisoning the caller's surrounding transaction.
        with transaction.atomic():
            line = StepLine.objects.create(
                job=job,
                action=" ".join(detail.split()) or action,
                scene=scene,
                scene_step=scene_step,
                scene_taken_at=scene_step.taken_at if scene_step is not None else None,
                producer_copy=_producer_copy.get() if scene_step is None else None,
            )
    except Exception as error:
        _failed(job, action, "record", error)

    try:
        yield
    finally:
        if line is not None:
            _clear(line, action)


def current(session: Session) -> str | None:
    """The newest line still owned by a running operation in this session."""
    live_since = timezone.now() - timedelta(seconds=settings.PRODUCER_DEAD_AFTER_SECONDS)
    latest = (
        StepLine.objects.filter(job__session=session, active=True)
        .filter(
            Q(producer_copy__isnull=True)
            | Q(
                producer_copy=F("job__session__producer_copy"),
                job__session__producer_running=True,
                job__session__producer_beat_at__gte=live_since,
            )
        )
        .filter(
            Q(scene_step__isnull=True)
            | Q(
                scene_step__status=SceneStep.Status.RUNNING,
                scene_step__taken_at=F("scene_taken_at"),
            )
        )
        .order_by("-started_at", "-id")
        .values_list("action", Coalesce("scene_step__scene__number", "scene__number"))
        .first()
    )
    if latest is None:
        return None
    action, number = latest
    text = f"Scene {number}: {action}" if number is not None else action[:1].upper() + action[1:]
    if len(text) > MAX_DISPLAY_LENGTH:
        return text[: MAX_DISPLAY_LENGTH - 1].rstrip() + "…"
    return text


def _clear(line: StepLine, action: str) -> None:
    # Hiding the line and reclaiming its row have separate commits. A failed
    # delete must not make a completed phase eligible for the bubble again.
    try:
        with transaction.atomic():
            StepLine.objects.filter(pk=line.pk).update(active=False)
    except Exception as error:
        _failed(line.job, action, "hide", error)
    try:
        with transaction.atomic():
            line.delete()
    except Exception as error:
        _failed(line.job, action, "clear", error)


def _failed(job: Job, action: str, operation: str, error: Exception) -> None:
    try:
        notices.post_notice(
            job,
            notices.STEP_LINE_FAILED,
            f"Could not {operation} the step line for {action}: {error}",
            Message.Level.PROBLEM,
        )
    except Exception:
        logger.exception("Could not record the step line failure for job %s", job.pk)
