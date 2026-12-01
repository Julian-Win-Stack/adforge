"""Show the newest running operation in the waiting bubble."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from django.db import transaction
from django.db.models import F, Q

from chat.models import Message, Session, StepLine

from . import notices
from .models import Job, SceneStep

logger = logging.getLogger(__name__)

MAKING_STARTING_PICTURE = "making the starting picture"
CHECKING_PICTURE = "checking the picture"
MAX_DISPLAY_LENGTH = 120


@contextmanager
def showing(
    job: Job, action: str, *, scene_step: SceneStep | None = None, detail: str = ""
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
                scene_step=scene_step,
                scene_taken_at=scene_step.taken_at if scene_step is not None else None,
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
    latest = (
        StepLine.objects.filter(job__session=session, active=True)
        .filter(
            Q(scene_step__isnull=True)
            | Q(
                scene_step__status=SceneStep.Status.RUNNING,
                scene_step__taken_at=F("scene_taken_at"),
            )
        )
        .order_by("-started_at", "-id")
        .values_list("action", "scene_step__scene__number")
        .first()
    )
    if latest is None:
        return None
    action, number = latest
    text = f"Scene {number}: {action}" if number is not None else action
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
