"""The shop owner's pause button (spec #247 point 14, spec #1183). Pausing is a flag on the
session, and it cuts the producer's turn in flight (agents/cut.py): its reply is never shown
and its unstarted calls never run. Code cancels every scene step still waiting for the worker
(it cost nothing), lets the ones the worker took finish the paid request in flight and stop
before their next one, keeping what they made (`stop_before_paid_work`, #1186), says so in
the chat itself, and leaves the producer one system note naming each, which it reads on its
next run. While the flag holds nothing starts the producer; the shop owner's next message or
plan card answer clears it (`clear`).

A Pause also puts the work on hold (`Session.on_hold_since`), which the owner writing does
not end: every producer tool that starts work is refused (loop.settle, by
`Tool.runs_while_paused`) until the producer calls resume with the owner's own words
(agents/resume_tool.py). While on hold a step that finishes is saved without a sound and wakes
nobody, and no Nudge is given (agents/tasks.py)."""

import json
from collections.abc import Callable

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from chat import messages
from chat.models import Message, Session
from gateway.models import ModelCall
from jobs.models import Job, SceneStep

from . import cut, page_customer_photos, page_video_watch, step_signals
from .loop import PAUSE_NOTE_ENDS, PAUSE_NOTE_TOLD
from .loop import PAUSE_NOTE_OPENS as PAUSE_NOTE_OPENS
from .models import SystemNote, step_agents
from .one_agent_scenes import MAKING_STEPS
from .producer import PRODUCER, STEP_NAMES

# What the chat shows as the pause takes hold. Code's line: the producer writes none.
PAUSED_NOTICE = "Paused. Nothing new is started until you write."


def paused_notice(finishing: int) -> str:
    """The chat's line for a pause, naming how many steps are still finishing."""
    if not finishing:
        return PAUSED_NOTICE
    steps = "1 step is" if finishing == 1 else f"{finishing} steps are"
    return f"{PAUSED_NOTICE} {steps} still finishing, and what they make is saved."


def pause(session: Session) -> None:
    """Pause `session`: cut the producer's turn in flight, cancel its scene steps the worker
    hasn't taken, keep those it has, say so in the chat, and tell the producer of both in one
    system note, which it reads on its next run. The producer isn't woken. A session paused
    already is left as it is.

    Under the session's lock, which a scene tool takes to start a step too, so a step is
    either started before the pause and cancelled by it, or refused. Each step is cancelled
    by one statement that only matches it while no worker has taken it, as the worker takes
    a step by one that only matches it while it runs: whichever comes first wins, and a step
    taken is kept."""
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        if locked.paused_at is not None:
            return
        locked.paused_at = timezone.now()
        # The hold lasts from its first Pause, so resume can name all that Pauses stopped.
        if locked.on_hold_since is None:
            locked.on_hold_since = locked.paused_at
        locked.save(update_fields=["paused_at", "on_hold_since"])
        cut.raise_stamp(locked)
        running = SceneStep.objects.filter(
            tool_call__session=session,
            tool_call__agent__in=step_agents(PRODUCER.name),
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
            session,
            role=Message.Role.NOTICE,
            level=Message.Level.INFO,
            text=paused_notice(len(kept)),
        )
        SystemNote.objects.create(
            session=session, kind=SystemNote.Kind.PAUSED, text=note(cancelled, kept)
        )


class StoppedByPause(Exception):
    """A step a worker took stopped before its next paid request: the shop owner pressed
    Pause after it started. What it already made is kept, as when a step gives up.
    `how_far` says how far it got, for the producer."""

    def __init__(self, how_far: str) -> None:
        self.how_far = how_far
        super().__init__(f"The shop owner paused while it ran. {how_far}")


class StoppedByDrop(StoppedByPause):
    """A step a worker took stopped before its next paid request: the shop owner dropped its
    ad after it started (spec #1192). What it already made is kept, without a sound."""

    def __init__(self, how_far: str) -> None:
        self.how_far = how_far
        Exception.__init__(self, f"The shop owner dropped the ad while it ran. {how_far}")


def stop_before_paid_work(step: SceneStep) -> Callable[[str], None]:
    """What a running step checks before each paid request (gateway.checked_before_paid_work):
    it stops, raising StoppedByPause, once the shop owner pressed Pause after the step
    started. By the pause's own note, not by the session's flag: the owner may have written
    again since, which ends the flag but not this step's stop. A request already sent is
    waited for and kept; a step started after the pause runs all its requests."""
    # The purposes of the paid requests this step was about to send, so the ones it sent
    # can be counted without its cheap checks.
    paid: set[str] = set()

    def sent_so_far() -> int:
        return ModelCall.objects.filter(
            tool_call=step.tool_call,
            created_at__gte=step.taken_at or step.started_at,
            purpose__in=paid,
            outcome=ModelCall.Outcome.SUCCEEDED,
        ).count()

    def check(purpose: str) -> None:
        if Job.with_dropped.filter(pk=step.scene.job_id, dropped_at__gt=step.started_at).exists():
            sent = sent_so_far()
            raise StoppedByDrop(
                f"It stopped before its next paid request ({purpose}), after {sent} paid "
                f"request{'' if sent == 1 else 's'} of its own whose results are kept."
            )
        if SystemNote.objects.filter(
            session_id=step.tool_call.session_id,
            kind=SystemNote.Kind.PAUSED,
            created_at__gt=step.started_at,
        ).exists():
            sent = ModelCall.objects.filter(
                tool_call=step.tool_call,
                created_at__gte=step.taken_at or step.started_at,
                purpose__in=paid,
                outcome=ModelCall.Outcome.SUCCEEDED,
            ).count()
            raise StoppedByPause(
                f"It stopped before its next paid request ({purpose}), after {sent} paid "
                f"request{'' if sent == 1 else 's'} of its own whose results are kept."
            )
        paid.add(purpose)

    return check


def clear(session: Session, message: Message) -> None:
    """End the pause on the owner's next message; continue without repeating old asks."""
    if Session.objects.filter(pk=session.pk, paused_at__isnull=False).update(paused_at=None):
        page_video_watch.resume_for_session(session)
        page_customer_photos.resume_for_session(session)


def note(cancelled: list[SceneStep], running: list[SceneStep]) -> str:
    """The producer's note of a pause: each step cancelled, its scene and what it was for (the
    call that started it, with its instruction and its why), and each step kept running."""
    parts = [PAUSE_NOTE_OPENS]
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
            "Still running, each finishing the paid request it sent, keeping what it made and "
            "starting no further one; what it made is saved without being shown to the shop "
            "owner (you'll be told how far it got): "
            + "; ".join(_what_it_was_for(step) for step in running)
            + "."
        )
    else:
        parts.append("Still running: none.")
    parts.append(f"{PAUSE_NOTE_TOLD} {PAUSE_NOTE_ENDS}")
    return " ".join(parts)


def _what_it_was_for(step: SceneStep) -> str:
    """Name the step and the tool call that started it."""
    name = f"scene {step.scene.number}'s {STEP_NAMES.get(step.kind, 'earlier work')}"
    call = step.tool_call
    called = f"{call.tool} {json.dumps(call.arguments, ensure_ascii=False)}"
    because = f', because "{call.why}"' if call.why else ""
    return f"{name}, from {called}{because}"
