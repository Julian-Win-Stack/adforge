"""Cut turns (spec #1183). The session's cut stamp only goes up: each press of Pause raises it.
A producer turn remembers the stamp it began under. Once the session's stamp is higher, the
turn is a cut turn, whatever happened to the pause since: its reply is never shown, and a
call of it that hasn't started is not run."""

import contextvars
import threading
from collections.abc import Callable, Sequence
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction

from chat.models import Message, Session
from jobs import notices

from .models import ToolCall

# What a call of a cut turn hands back to the agent, instead of running.
NOT_RUN = "Not run. The shop owner pressed Pause before this call started. Nothing was done."


class TurnCut(Exception):
    """The turn in flight was cut while its model call was still out."""


def raise_stamp(locked: Session) -> None:
    """Cut the producer's turn in flight in `locked`, a session row the caller holds the lock
    of. Pause calls this; so can any other action that cuts the turn."""
    locked.cut_stamp += 1
    locked.save(update_fields=["cut_stamp"])


def stamp_now(session: Session) -> int:
    """The session's cut stamp as the database has it now."""
    return int(Session.objects.values_list("cut_stamp", flat=True).get(pk=session.pk))


def is_cut(session_id: UUID | str, stamp: int | None, *, lock: bool = False) -> bool:
    """Whether a turn begun under `stamp` was cut since. With `lock`, under the session row's
    lock, held until the caller's transaction ends. No stamp: the agent can't be cut."""
    if stamp is None:
        return False
    rows = Session.objects.filter(pk=session_id)
    if lock:
        rows = rows.select_for_update()
    return bool(rows.values_list("cut_stamp", flat=True).get() > stamp)


def call_is_cut(call: ToolCall) -> bool:
    """Whether `call` belongs to a cut turn, looked at under the session's lock."""
    return is_cut(call.session_id, call.turn_stamp, lock=True)


def ask_unless_cut[T](session: Session, stamp: int | None, ask: Callable[[], T]) -> T:
    """Ask the model with `ask`, but stop waiting within CUT_POLL_SECONDS once the turn is
    cut, raising TurnCut; a late answer is thrown away. The model call runs on its own thread,
    with its own database connection. Inside a transaction a thread can't see what isn't
    committed yet, so there it is asked on this thread. A turn cut once its answer is in is
    the caller's to find, as it saves the answer."""
    if stamp is None or connection.in_atomic_block:
        return ask()
    outcome: dict[str, object] = {}
    done = threading.Event()
    context = contextvars.copy_context()

    def asking() -> None:
        try:
            outcome["answer"] = context.run(ask)
        except BaseException as error:  # Raised again on the waiting thread.
            outcome["error"] = error
        finally:
            connection.close()
            done.set()

    threading.Thread(target=asking, daemon=True, name=f"turn-{session.pk}").start()
    while not done.wait(settings.CUT_POLL_SECONDS):
        if is_cut(session.pk, stamp):
            raise TurnCut
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    return outcome["answer"]  # type: ignore[return-value]


def record_cut(session: Session, *, says: str, calls: list[str], why: str) -> None:
    """Keep what a turn cut before it was saved said and asked for, for a developer."""
    asked = ", ".join(calls) if calls else "no tools"
    said = f'It said: "{says}".' if says else "It said nothing."
    notices.record(
        session,
        notices.TURN_CUT,
        f"The producer's turn was cut {why}, so nothing of it was shown or run. {said} "
        f"It asked for: {asked}.",
        Message.Level.INFO,
    )


def note_not_run(session: Session, calls: Sequence[tuple[str, object]]) -> None:
    """Add the calls of a cut turn that were not run to the latest note of the pause, so the
    producer knows on its next run."""
    from .models import SystemNote

    if not calls:
        return
    with transaction.atomic():
        note = (
            session.system_notes.select_for_update()
            .filter(kind=SystemNote.Kind.PAUSED)
            .order_by("-created_at", "-id")
            .first()
        )
        if note is None:
            return
        named = "; ".join(_named(tool, arguments) for tool, arguments in calls)
        note.text += f" Not run because of the pause: {named}."
        note.save(update_fields=["text"])


def _named(tool: str, arguments: object) -> str:
    scene = arguments.get("scene") if isinstance(arguments, dict) else None
    return f"{tool} for scene {scene}" if scene is not None else tool
