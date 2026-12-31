"""Cut turns (spec #1183). The session's cut stamp only goes up: each press of Pause raises it,
and so does Send now while a turn is in flight (agents/send_now.py). A producer turn
remembers the stamp it began under. Once the session's stamp is higher, the turn is a cut
turn, whatever happened to the pause since: its reply is never shown, and a call of it that
hasn't started is not run."""

import contextvars
import threading
from collections.abc import Callable, Sequence
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction

from chat.models import Message, Session
from jobs import notices

from .models import ToolCall

# What a call of a cut turn hands back to the agent, instead of running: by a Pause, or by
# Send now.
CUT = "Not run. The shop owner pressed Pause before this call started."
NOT_RUN = f"{CUT} Nothing was done."
SEND_NOW_CUT = (
    "Not run. The shop owner's message came before this call started and is read at once, so "
    "you read it first."
)
SEND_NOW_NOT_RUN = f"{SEND_NOW_CUT} Nothing was done."
# What a call hands back when the shop owner wrote while the Producer was running the calls of
# its turn (spec #1357): the calls not started yet wait, so their message is read first.
OWNER_WROTE_NOT_RUN = (
    "Not run. The shop owner wrote while you were working, so you read their message before "
    "this call started. Nothing was done. Ask for it again if it is still wanted after what "
    "they said."
)


def cut_by_send_now(session_id: UUID | str) -> bool:
    """Whether the shop owner's latest cut in the session was Send now, not Pause."""
    return bool(Session.objects.filter(pk=session_id, cut_by=Session.CutBy.SEND_NOW).exists())


def not_started(session_id: UUID | str) -> str:
    """What a call of a cut turn hands back, refused as it starts."""
    return SEND_NOW_CUT if cut_by_send_now(session_id) else CUT


def not_run(session_id: UUID | str) -> str:
    """What a call of a cut turn hands back, answered without running."""
    return SEND_NOW_NOT_RUN if cut_by_send_now(session_id) else NOT_RUN


# The turn whose model call runs on this context, as (session id, stamp), for work inside it
# to look whether it was cut.
_turn: contextvars.ContextVar[tuple[object, int] | None] = contextvars.ContextVar(
    "cut_turn", default=None
)


def this_turn_was_cut() -> bool:
    """Whether the turn whose model call is running here was cut since it began: what it
    would still tell the shop owner is thrown away with it."""
    turn = _turn.get()
    return turn is not None and is_cut(turn[0], turn[1])  # type: ignore[arg-type]


class TurnCut(Exception):
    """The turn in flight was cut while its model call was still out."""


def raise_stamp(locked: Session, by: str = Session.CutBy.PAUSE) -> None:
    """Cut the producer's turn in flight in `locked`, a session row the caller holds the lock
    of, `by` Pause or Send now."""
    locked.cut_stamp += 1
    locked.cut_by = by
    locked.save(update_fields=["cut_stamp", "cut_by"])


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

    def asking_in_turn() -> T:
        _turn.set((session.pk, stamp))
        return ask()

    def asking() -> None:
        try:
            outcome["answer"] = context.run(asking_in_turn)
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


def record_cut(session: Session, *, says: str | None, calls: list[str] | None, why: str) -> None:
    """Keep what a turn cut before it was saved said and asked for, for a developer. No
    `says` and `calls`: its model's answer never came."""
    if says is None or calls is None:
        what = "Its model's answer never came, so it is not known."
    else:
        said = f'It said: "{says}".' if says else "It said nothing."
        asked = ", ".join(calls) if calls else "no tools"
        what = f"{said} It asked for: {asked}."
    notices.record(
        session,
        notices.TURN_CUT,
        f"The producer's turn was cut {why}, so nothing of it was shown or run. {what}",
        Message.Level.INFO,
    )


def note_not_run(session: Session, calls: Sequence[tuple[str, object]]) -> None:
    """Add the calls of a cut turn that were not run to what the producer reads next of the
    cut: the latest note of the pause, or the line of the message sent now."""
    from .models import SystemNote

    if not calls:
        return
    if cut_by_send_now(session.pk):
        _note_not_run_for_send_now(session, calls)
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


def _note_not_run_for_send_now(session: Session, calls: Sequence[tuple[str, object]]) -> None:
    """Add the calls not run to the newest message sent now that the producer hasn't been
    given yet."""
    with transaction.atomic():
        Session.objects.select_for_update().get(pk=session.pk)
        message = (
            session.messages.filter(send_now_cut__isnull=False, producer_given_at__isnull=True)
            .order_by("-seq")
            .first()
        )
        if message is None:
            return
        cut_turn = dict(message.send_now_cut or {})
        cut_turn["not_run"] = [
            *cut_turn.get("not_run", []),
            *(_named(tool, arguments) for tool, arguments in calls),
        ]
        message.send_now_cut = cut_turn
        message.save(update_fields=["send_now_cut"])


def _named(tool: str, arguments: object) -> str:
    scene = arguments.get("scene") if isinstance(arguments, dict) else None
    return f"{tool} for scene {scene}" if scene is not None else tool
