"""The shop owner's pause button (spec #247 point 14). Pausing is a flag on the session: code
cancels every scene step still waiting for the worker (it cost nothing), lets the ones the
worker took finish and keeps them, and leaves the producer one system note naming each. While
the flag holds, every producer tool that spends answers paused (loop.settle, by
`Tool.runs_while_paused`), so starting nothing is the tools' rule; the shop owner's next
message clears it (`clear`)."""

import json

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from chat import messages
from chat.models import Message, Session
from jobs.models import SceneStep

from . import page_video_watch, step_signals
from .models import SystemNote
from .one_agent_scenes import MAKING_STEPS
from .producer import PRODUCER, STEP_NAMES

# What the chat shows as the pause takes hold, before the producer's own line.
PAUSED_NOTICE = "Paused. Nothing new is started until you write."

# How the producer's note of a pause opens.
PAUSE_NOTE_OPENS = "The shop owner pressed pause."


def pause(session: Session, *, wake: bool = True) -> None:
    """Pause `session`: cancel its producer's scene steps the worker hasn't taken, keep those
    it has, and tell the producer of both in one system note, then wake it to read it unless
    not to `wake` it (another session is working: it reads the note when it next works). A
    session paused already is left as it is.

    Under the session's lock, which a scene tool takes to start a step too, so a step is
    either started before the pause and cancelled by it, or refused. Each step is cancelled
    by one statement that only matches it while no worker has taken it, as the worker takes
    a step by one that only matches it while it runs: whichever comes first wins, and a step
    taken is kept."""
    from .tasks import wake_producer

    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        if locked.paused_at is not None:
            return
        locked.paused_at = timezone.now()
        locked.save(update_fields=["paused_at"])
        running = SceneStep.objects.filter(
            tool_call__session=session,
            tool_call__agent=PRODUCER.name,
            status=SceneStep.Status.RUNNING,
        )
        # A fix's step queued again to carry it on (with the shop owner's answer, or after an
        # earlier pause) has its clip in the ad already: cancelling it would drop that clip.
        # It is kept, and its fix parks before its next try, as a fix the worker took does.
        queued = list(
            running.filter(
                Q(agent_fix__isnull=True) | Q(kind__in=MAKING_STEPS), taken_at__isnull=True
            ).values_list("pk", flat=True)
        )
        now = timezone.now()
        cancelled_ids = [
            pk
            for pk in queued
            if SceneStep.objects.filter(
                pk=pk, status=SceneStep.Status.RUNNING, taken_at__isnull=True
            ).update(
                status=SceneStep.Status.CANCELLED,
                reason="The shop owner paused before a worker took it.",
                finished_at=now,
            )
        ]
        in_order = ("started_at", "id")
        cancelled = list(
            SceneStep.objects.filter(pk__in=cancelled_ids)
            .select_related("scene", "tool_call")
            .order_by(*in_order)
        )
        kept = list(running.select_related("scene", "tool_call").order_by(*in_order))
        for step in cancelled:
            step_signals.say_cancelled(step)
        messages.add(
            session, role=Message.Role.NOTICE, level=Message.Level.INFO, text=PAUSED_NOTICE
        )
        SystemNote.objects.create(
            session=session, kind=SystemNote.Kind.PAUSED, text=note(cancelled, kept)
        )
        if wake:
            wake_producer(str(session.pk))


def clear(session: Session, message: Message) -> None:
    """End the pause on the owner's next message; continue without repeating old asks."""
    if Session.objects.filter(pk=session.pk, paused_at__isnull=False).update(paused_at=None):
        page_video_watch.resume_for_session(session)


def note(cancelled: list[SceneStep], running: list[SceneStep]) -> str:
    """The producer's note of a pause: each step cancelled, its scene and what it was for (the
    call that started it, with its instruction and its why), and each step kept running."""
    parts = [f"{PAUSE_NOTE_OPENS} Tools that start new work answer paused until they write."]
    if cancelled:
        parts.append(
            "Cancelled before a worker took them: "
            + "; ".join(_what_it_was_for(step) for step in cancelled)
            + "."
        )
    else:
        parts.append("No step was waiting, so none was cancelled.")
    if running:
        parts.append(
            "Still running, and kept when they finish (you'll be told): "
            + "; ".join(_what_it_was_for(step) for step in running)
            + "."
        )
    else:
        parts.append("Still running: none.")
    parts.append(
        "If the shop owner hasn't written since, tell them in one line that you paused and "
        "what is still finishing, then wait. After their message, call again the tools still "
        "needed."
    )
    return " ".join(parts)


def _what_it_was_for(step: SceneStep) -> str:
    """Name the step and the tool call that started it."""
    name = f"scene {step.scene.number}'s {STEP_NAMES.get(step.kind, 'earlier work')}"
    call = step.tool_call
    called = f"{call.tool} {json.dumps(call.arguments, ensure_ascii=False)}"
    because = f', because "{call.why}"' if call.why else ""
    return f"{name}, from {called}{because}"
