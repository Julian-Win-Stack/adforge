"""Send now (spec #1183): the shop owner makes the Producer read a waiting message at once.
With a Producer turn in flight it cuts that turn as a Pause does (agents/cut.py): a model
call out is abandoned and its answer thrown away, a tool call running finishes, calls not
yet started are not run. Nothing else stops: steps being made keep running and report as
usual, nothing is cancelled, and the chat is not paused. The Producer then starts a new turn
and reads every waiting message in the order typed, with one line from the app directly
before the message sent now (`line`). Before the chat's first Ideas card a message is read so
without a press (`read_at_once`). With no turn in flight it is an ordinary send."""

from datetime import timedelta
from typing import NotRequired, TypedDict

from django.conf import settings
from django.db.models import QuerySet
from django.utils import timezone

from chat.messages import next_change
from chat.models import Message, Session
from jobs.models import PlanCard, Scene, SceneStep

from . import cut
from .models import step_agents
from .producer import PRODUCER, STEP_NAMES

# How the app's line before a message sent now opens. True whether the cut turn had asked
# for anything or not: a turn cut while its model call was out never asked for anything.
SEND_NOW_OPENS = (
    "The shop owner used Send now on the next message, so you read it now, before anything "
    "your last turn hadn't started."
)
# The same line when the app cut the turn by itself, since no ideas were shown yet.
READ_AT_ONCE_OPENS = (
    "The shop owner wrote the next message before any ideas were shown, so you read it now, "
    "before anything your last turn hadn't started."
)
SEND_NOW_ASKS = "Answer this message first, then carry on with what is still wanted."


class SendNowCut(TypedDict):
    """What the app's line before a message sent now names: the calls of the cut turn that
    weren't run, and the steps still being made as it was sent. `by_app`: the owner only sent
    it, and the app had it read at once (`read_at_once`)."""

    not_run: list[str]
    making: list[str]
    by_app: NotRequired[bool]


def is_waiting(message: Message, locked: Session) -> bool:
    """Whether `message` still waits for the Producer, so Send now can deliver it."""
    return (
        message.role == Message.Role.USER
        and not message.pasted_page
        and not message.taken_by_code
        and message.answers_plan_card_id is None
        and message.seq > locked.producer_read_up_to
    )


def read_at_once(locked: Session, message: Message) -> None:
    """Have a message sent before the chat's first Ideas card read at once, rather than after a
    turn still writing ideas its words may change. The caller is as for `send_now`."""
    beat = locked.producer_beat_at
    dead_since = timezone.now() - timedelta(seconds=settings.PRODUCER_DEAD_AFTER_SECONDS)
    if beat is not None and beat < dead_since:  # Its worker died: no turn is left to cut.
        return
    if (
        turn_in_flight(locked)
        and not PlanCard.objects.filter(session=locked).exists()
        and not Scene.objects.filter(job__session=locked).exists()
    ):
        send_now(locked, message, by_app=True)


def send_now(locked: Session, message: Message, *, by_app: bool = False) -> None:
    """Use Send now on waiting `message` of `locked`, a session row the caller holds the lock
    of. From now on the message can't be edited or removed. A Producer turn in flight is cut,
    and the steps being made are kept for the Producer's line. The caller wakes the Producer
    and ends a pause as for any message sent."""
    # A message sent now that hasn't been gathered yet already cut the turn: this one is read
    # in the same new turn, so it cuts nothing more.
    already_cut = locked.messages.filter(
        send_now_cut__isnull=False, seq__gt=locked.producer_read_up_to
    ).exists()
    if message.sent_now_at is not None or (by_app and already_cut):
        return
    message.sent_now_at = timezone.now()
    message.change = next_change(locked)
    fields = ["sent_now_at", "change"]
    if turn_in_flight(locked) and not already_cut:
        cut_turn: SendNowCut = {"not_run": [], "making": _being_made(locked)}
        if by_app:
            cut_turn["by_app"] = True
        message.send_now_cut = cut_turn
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


def line(cut_turn: SendNowCut) -> str:
    """The app's line given directly before a message sent now that cut a turn."""
    parts = [READ_AT_ONCE_OPENS if cut_turn.get("by_app") else SEND_NOW_OPENS]
    if not_run := cut_turn.get("not_run"):
        parts.append(f"Not run from your last turn: {'; '.join(not_run)}.")
    making = "; ".join(cut_turn.get("making") or []) or "nothing"
    parts.append(f"Still being made: {making}.")
    parts.append(SEND_NOW_ASKS)
    return " ".join(parts)


def _being_made(session: Session) -> list[str]:
    """Each Producer step still running in `session`, oldest first, by its scene."""
    running: QuerySet[SceneStep] = (
        SceneStep.objects.filter(
            tool_call__session=session,
            tool_call__agent__in=step_agents(PRODUCER.name),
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
