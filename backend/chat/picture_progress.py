"""Track only drawn pictures that the shop owner will see in the chat."""

import logging
from collections.abc import Collection, Sequence
from datetime import timedelta
from statistics import median
from typing import TypedDict

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from adforge import monitoring
from agents.models import ToolCall
from jobs import notices, step_lines
from jobs.models import HISTORICAL_SCENE_WORK, SceneStep

from .models import Message, PictureProgress, Session

logger = logging.getLogger(__name__)

HEADER = "X-Picture-Progress"


class ActivePicture(TypedDict):
    key: str
    elapsed_seconds: float
    usual_seconds: float
    width: int
    height: int
    caption: str | None


class Landing(TypedDict):
    key: str
    seq: int


class Progress(TypedDict):
    active: list[ActivePicture]
    landed: list[Landing]


def start(call: ToolCall, size: str) -> None:
    """Keep the first start. A replay of the paid work never creates a second frame. Only an
    owner-requested picture has one: a scene's starting picture shows in the chat only when
    it is filmed (#1970). Frames saved with a scene step before then still close as before."""
    try:
        claim = step_lines.producer_claim()
        if claim is None:
            return
        width, height = (int(side) for side in size.split("x", maxsplit=1))
        with transaction.atomic():
            drawing, new = PictureProgress.objects.get_or_create(
                tool_call=call,
                defaults={
                    "producer_copy": claim,
                    "width": width,
                    "height": height,
                    "usual_seconds": _recent_usual(scene=False),
                },
            )
            if not new and drawing.landing_id is None:
                changes: dict[str, object] = {}
                if drawing.stopped_at is not None:
                    # Only a fresh draw reaches this hook. Keep its key, time and estimate.
                    changes.update(producer_copy=claim, stopped_at=None)
                if (drawing.width, drawing.height) != (width, height):
                    changes.update(width=width, height=height)
                if changes:
                    PictureProgress.objects.filter(pk=drawing.pk, landing__isnull=True).update(
                        **changes
                    )
    except Exception as error:
        _failed(call.session, "start", error)


def land(call: ToolCall, message: Message) -> None:
    """Pair the frame with the message showing the picture, inside the same commit."""
    try:
        with transaction.atomic():
            PictureProgress.objects.filter(tool_call=call, landing__isnull=True).update(
                landing=message, stopped_at=timezone.now()
            )
    except Exception as error:
        _failed(call.session, "tie the frame to its picture", error)


def worker_restarted() -> None:
    """The replacement worker owns none of the previous worker's active frames."""
    try:
        with transaction.atomic():
            PictureProgress.objects.filter(stopped_at__isnull=True).update(
                stopped_at=timezone.now()
            )
    except Exception as error:
        monitoring.failed(
            notices.PICTURE_PROGRESS_FAILED.name,
            f"Could not close the previous worker's picture progress: {error}",
        )


def usual_seconds(samples: Sequence[float], *, scene: bool) -> float:
    """Use the most recent 20 completed times, once there are at least five."""
    recent = samples[:20]
    if len(recent) < 5:
        return 60 if scene else 30
    return float(median(recent))


def for_poll(
    session: Session, sequences: Collection[int], *, after: int, picture_keys: Collection[int]
) -> Progress:
    """The poll names only live work and new messages that replaced a frame."""
    try:
        with transaction.atomic():
            return _for_poll(session, sequences, after=after, picture_keys=picture_keys)
    except Exception as error:
        _failed(session, "read", error)
        return {"active": [], "landed": []}


def _for_poll(
    session: Session, sequences: Collection[int], *, after: int, picture_keys: Collection[int]
) -> Progress:
    now = timezone.now()
    tracked = PictureProgress.objects.filter(tool_call__session=session)
    landed: list[Landing] = [
        {"key": str(key), "seq": seq}
        for key, seq in tracked.filter(pk__in=picture_keys, landing__seq__in=sequences)
        .order_by("landing__seq")
        .values_list("pk", "landing__seq")
    ]
    active: list[ActivePicture] = []
    if session.paused_at is not None:
        return {"active": active, "landed": landed}

    live_producer = Q(
        scene_step__isnull=True,
        producer_copy=F("tool_call__session__producer_copy"),
        tool_call__session__producer_running=True,
        tool_call__session__producer_beat_at__gte=now
        - timedelta(seconds=settings.PRODUCER_DEAD_AFTER_SECONDS),
        tool_call__finished_at__isnull=True,
    )
    live_scene = (
        Q(
            scene_step__status=SceneStep.Status.RUNNING,
            scene_step__seen_at__gte=now - timedelta(seconds=settings.STEP_DEAD_AFTER_SECONDS),
        )
        & ~Q(scene_step__kind=HISTORICAL_SCENE_WORK)
        # A dropped ad's work still finishing is saved without a sound.
        & ~Q(scene_step__scene__job__dropped_at__isnull=False)
    )
    # A picture can land between fetching the messages and fetching this status. Keep its
    # frame until the poll that actually includes its message.
    after = max(after, max(sequences, default=after))
    unseen_landing = Q(pk__in=picture_keys, landing__seq__gt=after) & ~Q(
        landing__role=Message.Role.WITHDRAWN
    )
    drawings = list(
        tracked.filter(((live_producer | live_scene) & Q(stopped_at__isnull=True)) | unseen_landing)
        .select_related("scene_step__scene__job")
        .order_by("started_at", "pk")
    )
    if not drawings:
        return {"active": active, "landed": landed}

    several_ads = any(drawing.scene_step_id is not None for drawing in drawings) and (
        session.jobs.count() > 1
    )
    for drawing in drawings:
        step = drawing.scene_step
        caption = None
        if step is not None:
            caption = f"Scene {step.scene.number} picture"
            if several_ads:
                caption = f"Ad {step.scene.job.number} · {caption}"
        active.append(
            {
                "key": str(drawing.pk),
                "elapsed_seconds": max(
                    0, ((drawing.stopped_at or now) - drawing.started_at).total_seconds()
                ),
                "usual_seconds": drawing.usual_seconds,
                "width": drawing.width,
                "height": drawing.height,
                "caption": caption,
            }
        )
    return {"active": active, "landed": landed}


def _recent_usual(*, scene: bool) -> float:
    recent = (
        PictureProgress.objects.filter(
            scene_step__isnull=not scene, landing__isnull=False, stopped_at__gt=F("started_at")
        )
        .order_by("-stopped_at", "-pk")
        .values_list("started_at", "stopped_at")[:20]
    )
    return usual_seconds(
        [(end - start).total_seconds() for start, end in recent if end is not None], scene=scene
    )


def _failed(session: Session, action: str, error: Exception) -> None:
    try:
        notices.record(
            session,
            notices.PICTURE_PROGRESS_FAILED,
            f"Could not {action} picture progress: {error}",
            Message.Level.PROBLEM,
        )
    except Exception:
        logger.exception("Could not record the picture progress failure for %s", session.pk)
