"""The producer's resume tool (spec #1183): it ends the hold a Pause put on the work. Only a
message the shop owner sent after the Pause can carry the work on, so the producer copies the
owner's own words, and code checks they are there."""

from datetime import datetime

from django.db import transaction
from pydantic import Field

from chat.models import Session
from jobs.models import SceneStep

from . import producer_history
from .loop import (
    PAUSE_NOTE_ENDS,
    PAUSE_NOTE_OPENS,
    PAUSE_NOTE_TOLD,
    RESUMED,
    Refused,
    Tool,
    owner_messages_since,
)
from .models import SystemNote, ToolCall
from .owner_quotes import QuoteNotFound, check_quotes
from .producer_scenes import STEP_NAMES

# How a note of a Pause pressed before the hold existed opens.
OLD_PAUSE_NOTE_OPENS = "The shop owner pressed pause."

NOT_ON_HOLD = "the work is not on hold, so there is nothing to resume."
NOT_THEIR_WORDS = (
    "those words are not in a message the shop owner sent after the Pause. Copy their exact "
    "words that mean the work carries on; if no message of theirs says so, answer them and "
    "start nothing."
)


class Resume(Tool):
    """Carry the work on after the shop owner's Pause. Call it only when a message the owner
    sent after the Pause means the work should carry on, with or without changes. Then call
    again the tools still needed: until it succeeds, every tool that starts work is refused."""

    name = "resume"
    runs_while_paused = True
    owner_words: str = Field(
        description="The shop owner's exact words, copied from a message they sent after the "
        "Pause, that mean the work carries on. One word such as go is enough."
    )
    carries_on: str = Field(description="One line: what carries on and what is dropped.")

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            session = Session.objects.select_for_update().get(pk=call.session_id)
            since = session.on_hold_since
            if since is None:
                raise Refused(NOT_ON_HOLD)
            # Only words sent after the newest Pause carry the work on.
            newest = (
                session.system_notes.filter(kind=SystemNote.Kind.PAUSED, created_at__gte=since)
                .order_by("-created_at")
                .values_list("created_at", flat=True)
                .first()
            ) or since
            try:
                check_quotes(
                    owner_messages_since(session, newest),
                    [self.owner_words.strip()],
                )
            except QuoteNotFound as error:
                raise Refused(NOT_THEIR_WORDS) from error
            session.on_hold_since = None
            session.save(update_fields=["on_hold_since"])
        return " ".join([RESUMED, *_stopped(session, since), *_finished(session, since)])


def _stopped(session: Session, since: datetime) -> list[str]:
    """What the Pause cancelled or cut, as its notes say, to call again if still wanted."""
    stopped = [
        producer_history.system_note(note)
        .removeprefix(PAUSE_NOTE_OPENS)
        .removeprefix(OLD_PAUSE_NOTE_OPENS)
        .replace(PAUSE_NOTE_ENDS, "")
        .replace(PAUSE_NOTE_TOLD, "")
        .strip()
        for note in session.system_notes.filter(
            kind=SystemNote.Kind.PAUSED, created_at__gte=since
        ).order_by("created_at", "id")
    ]
    said = " ".join(" ".join(each.split()) for each in stopped if each)
    return [f"What the Pause stopped (call again what is still wanted): {said}"] if said else []


def _finished(session: Session, since: datetime) -> list[str]:
    """The steps that finished while the work was on hold: saved, never shown to the owner."""
    held = (
        SceneStep.objects.filter(
            tool_call__session=session,
            status=SceneStep.Status.FINISHED,
            finished_at__gte=since,
        )
        .select_related("scene__job")
        .order_by("finished_at", "id")
    )
    names = [f"scene {step.scene.number}'s {STEP_NAMES.get(step.kind, 'work')}" for step in held]
    if not names:
        return []
    return [
        "Finished while on hold, saved and not shown to the shop owner: " + "; ".join(names) + "."
    ]
