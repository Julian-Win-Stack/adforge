"""The producer's resume tool (spec #1183): it ends the hold a Pause put on the work. Only a
message the shop owner sent after the Pause can carry the work on, so the producer copies the
owner's own words, and code checks they are there."""

from datetime import datetime
from typing import TYPE_CHECKING

from django.db import transaction
from pydantic import Field

from chat import messages
from chat.models import Message, Session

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

if TYPE_CHECKING:
    from .tasks import HeldResults

# How a note of a Pause pressed before the hold existed opens.
OLD_PAUSE_NOTE_OPENS = "The shop owner pressed pause."

# How resume tells the producer what became of each result that finished on hold (#1189).
SHOWN_ON_HOLD = "Finished on hold and now shown to the shop owner:"
KEPT_ON_HOLD = (
    "Finished on hold and not shown, as its scene, its ad or the ad's chosen plan changed "
    "since it started (or that can't be told); saved, and reusable if it still suits:"
)

# How the chat's line opens when resume ends the hold (spec #1353), the pair of the Pause's
# "Paused." line; the producer's one-line `carries_on` follows it.
RESUMED_NOTICE = "Resumed."

NOT_ON_HOLD = "The work is not on hold, so there was nothing to resume."
NOT_THEIR_WORDS = (
    "those words are not in a message the shop owner sent after the Pause. Copy their exact "
    "words from the message you are acting on; if their message says to wait, stop, talk or "
    "decide first, answer them and start nothing."
)


class Resume(Tool):
    """Carry the work on after the shop owner's Pause. Call it when a message the owner sent
    after the Pause asks for a change you are sure of, corrects something, or asks or says
    something that changes nothing; not when it says to wait, stop, talk or decide first, or
    you can't tell what they want. Then call again the tools still needed: until it succeeds,
    every tool that starts work is refused."""

    name = "resume"
    runs_while_paused = True
    owner_words: str = Field(
        description="The shop owner's exact words, copied from the message they sent after the "
        "Pause that you are acting on. A question that changes nothing counts. A few words are "
        "enough."
    )
    carries_on: str = Field(
        description="One line: what carries on and what is dropped. It is shown in the chat "
        "to the shop owner after 'Resumed.', so write it for them in plain words."
    )

    def run(self, call: ToolCall) -> str:
        from .tasks import lock_for_resume, show_held_results

        with transaction.atomic():
            session = lock_for_resume(call.session_id)
            since = session.on_hold_since
            if since is None:
                return NOT_ON_HOLD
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
            messages.add(
                session,
                role=Message.Role.NOTICE,
                level=Message.Level.INFO,
                text=" ".join([RESUMED_NOTICE, *self.carries_on.split()]),
            )
            # In the same transaction, so a failure leaves the work on hold, nothing shown.
            held = show_held_results(session)
        return " ".join([RESUMED, *_stopped(session, since), *_finished(held)])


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


def _finished(held: HeldResults) -> list[str]:
    """What became of the steps that finished while the work was on hold."""
    said = []
    for opens, names in [
        (SHOWN_ON_HOLD, held.shown),
        (KEPT_ON_HOLD, held.kept),
    ]:
        if names:
            said.append(f"{opens} {'; '.join(names)}.")
    return [*said, *held.not_in_chat]
