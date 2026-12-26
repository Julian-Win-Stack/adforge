"""Each step a viewer takes in the feedback box under a shared video (ticket #2112): the box
came on the page, a pick, a switch, an unpick, words sent or taken back, a button pressed.
Where the last answer is all `SharedAnswer` keeps, these say how they got there. Closing the box
a locked Download opens is kept the same way.

A step is a `shared_asked` row whose details name it in `step`; a row of that kind with no step
is the question coming on screen, as before. It has no kind of its own because that needs a
migration, and the live branch and main end at different ones. Words typed and not sent are
never kept, only that they wrote; words taken back were sent before, so they are (ticket
#2117)."""

from collections.abc import Iterable, Set
from dataclasses import dataclass
from typing import Any

from .models import Row, SharedAnswer

# What the page itself may report. The rest is recorded where the answer is saved.
FROM_THE_PAGE = {
    "opened": "Feedback box opened",
    "give_feedback": "Pressed Give feedback",
    "change": "Pressed Change",
    "writing": "Started writing",
    "watch_again": "Pressed Watch again",
    "keep_watching": "Pressed Keep watching",
    "fix_free": "Pressed Fix it free in AdForge",
    "make_another": "Pressed Make another ad free",
    "change_free": "Pressed Change it free in AdForge",
    # Not in the feedback box: the box a locked Download opens (ticket #2115).
    "card_closed": "Closed the card box",
}
# Where they wrote: the row under the answers, or the box after an answer.
_BOXES = ("own_words", "follow_up")
_LONGEST_VIDEO = 24 * 60 * 60


@dataclass(frozen=True)
class Look:
    """Where an answer came from: the page load, how far into the video, the box its words were
    written in, and the browser."""

    page: str = ""
    video_at: float | None = None
    box: str = ""
    user_agent: str = ""


def seconds_in(given: object) -> float | None:
    """How far into the video the page says it was, or None when it doesn't say."""
    if isinstance(given, bool) or not isinstance(given, int | float):
        return None
    return float(given) if 0 <= given <= _LONGEST_VIDEO else None


def box(given: object) -> str:
    return given if isinstance(given, str) and given in _BOXES else ""


def step(row: Row) -> str | None:
    """The step a row is, or None for any other row."""
    return row.details.get("step") if row.kind == Row.Kind.SHARED_ASKED else None


def is_a(row: Row, kind: Row.Kind) -> bool:
    """Whether the row is of this kind and not a step in the box."""
    return row.kind == kind and not step(row)


def between(was: str | None, had: str, now: str | None, has: str) -> list[dict[str, Any]]:
    """The steps from one kept answer and its words to the next. Words with no pick are no pick.
    Sent words that go with no others in their place were taken back: the page puts them in the
    row to edit, so they were erased there."""
    before, after = (None if one == SharedAnswer.Answer.OWN_WORDS else one for one in (was, now))
    steps: list[dict[str, Any]] = []
    if before != after:
        if before and after:
            steps.append({"step": "switched", "from": before, "to": after})
        elif after:
            steps.append({"step": "picked", "to": after})
        else:
            steps.append({"step": "unpicked", "from": before})
    if has and has != had:
        steps.append({"step": "sent", "text": has})
    elif had and not has:
        steps.append({"step": "took_back", "text": had, "box": "own_words"})
    return steps


def unsent(rows: Iterable[Row]) -> set[int]:
    """The "started writing" rows, by id, whose box sent nothing, not even an
    emptied row, in the same page load."""
    rows = list(rows)

    def place(row: Row) -> tuple[Any, ...]:
        return row.shared_video_id, row.viewer, row.page, row.details.get("box")

    sent = {place(row) for row in rows if step(row) in ("sent", "took_back")}
    return {row.pk for row in rows if step(row) == "writing" and place(row) not in sent}


def words(row: Row, unsent: Set[int]) -> str:
    """The step in words: "Picked: Yes, I'd post it (0:12 into the video)"."""
    from .timeline import clock  # The timeline reads this one.

    said = row.details
    match name := str(step(row)):
        case "picked":
            told = f"Picked: {_label(said['to'])}"
        case "switched":
            told = f"Switched: {_label(said['from'])} → {_label(said['to'])}"
        case "unpicked":
            told = f"Unpicked: {_label(said['from'])}"
        case "sent":
            told = f"Sent words: “{said['text']}”"
        case "took_back":
            told = f"Took back their words: “{said['text']}”"
        case _:
            told = FROM_THE_PAGE.get(name, name)
            if row.pk in unsent:
                told += ", didn't send"
    at = said.get("video_at")
    return told if at is None else f"{told} ({clock(at)} into the video)"


def _label(answer: str) -> str:
    return str(SharedAnswer.Answer(answer).label)
