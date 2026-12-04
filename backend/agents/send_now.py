"""Send now (spec #1183): the shop owner makes the Producer read a waiting message at once.
With a Producer turn in flight it cuts that turn as a Pause does (agents/cut.py): a model
call out is abandoned and its answer thrown away, a tool call running finishes, calls not
yet started are not run. Nothing else stops: steps being made keep running and report as
usual, nothing is cancelled, and the chat is not paused. The Producer then starts a new turn
and reads every waiting message in the order typed, with one line from the app directly
before the message sent now (`line`). With no turn in flight it is an ordinary send."""

from typing import Any

from django.db.models import QuerySet
from django.utils import timezone

from chat.messages import next_change
from chat.models import Message, Session
from jobs.models import SceneStep

from . import cut
from .producer import PRODUCER, STEP_NAMES

# How the app's line before a message sent now opens.
SEND_NOW_OPENS = "The shop owner used Send now on the next message, which cut off your turn."


def is_waiting(message: Message, locked: Session) -> bool:
    """Whether `message` still waits for the Producer, so Send now can deliver it."""
    return (
        message.role == Message.Role.USER
        and not message.pasted_page
        and not message.taken_by_code
        and message.answers_plan_card_id is None
        and message.seq > locked.producer_read_up_to
    )


def send_now(locked: Session, message: Message) -> None:
    """Use Send now on waiting `message` of `locked`, a session row the caller holds the lock
    of. From now on the message can't be edited or removed. A Producer turn in flight is cut,
    and the steps being made are kept for the Producer's line. The caller wakes the Producer
    and ends a pause as for any message sent."""
    if message.sent_now_at is not None:
        return
    message.sent_now_at = timezone.now()
    message.change = next_change(locked)
    fields = ["sent_now_at", "change"]
    if turn_in_flight(locked):
        message.send_now_cut = {"not_run": [], "making": _being_made(locked)}
        fields.append("send_now_cut")
        cut.raise_stamp(locked, by=Session.CutBy.SEND_NOW)
    message.save(update_fields=fields)


def turn_in_flight(locked: Session) -> bool:
    """Whether a Producer turn is in flight: it is working and has gathered its conversation
    since it last went idle."""
    gathered = locked.producer_gathered_at
    idle = locked.producer_idle_since
    return (
        locked.paused_at is None
        and locked.producer_running
        and gathered is not None
        and (idle is None or idle < gathered)
    )


def line(cut_turn: dict[str, Any]) -> str:
    """The app's line given directly before a message sent now that cut a turn."""
    not_run = "; ".join(cut_turn.get("not_run") or []) or "nothing"
    making = "; ".join(cut_turn.get("making") or []) or "nothing"
    return (
        f"{SEND_NOW_OPENS} Not run from that turn: {not_run}. Still being made: {making}. "
        "Answer this message first, then carry on with what is still wanted."
    )


def _being_made(session: Session) -> list[str]:
    """Each Producer step still running in `session`, oldest first, by its scene."""
    running: QuerySet[SceneStep] = (
        SceneStep.objects.filter(
            tool_call__session=session,
            tool_call__agent=PRODUCER.name,
            status=SceneStep.Status.RUNNING,
        )
        .select_related("scene__job")
        .order_by("started_at", "id")
    )
    several = session.jobs.count() > 1
    named = []
    for step in running:
        ad = f"ad {step.scene.job.number}, " if several else ""
        named.append(f"{ad}scene {step.scene.number}'s {STEP_NAMES.get(step.kind, 'work')}")
    return named
