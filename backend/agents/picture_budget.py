"""Keep the Producer's latest library and media in view within the image limit."""

import json
import re
from collections.abc import Iterable, Sequence
from typing import Literal

from gateway.types import Happened, StepFinished, ToolUse
from jobs.clip_judge import MOST_PICTURES

from .models import ToolCall

MOST_OLDER_PICTURES = 30
# Each fresh answer fits beside the other at the model's image limit.
MOST_LIBRARY_SHEETS = MOST_PICTURES // 2
MOST_SEE_PICTURES = MOST_PICTURES - MOST_LIBRARY_SHEETS
PAGE_TOOLS = frozenset({"read_page", "use_photos", "see_page"})
type PictureGroup = Literal["library", "see"]


def _group(call: ToolCall | ToolUse) -> PictureGroup | None:
    if call.tool in PAGE_TOOLS or (call.tool == "see" and call.arguments.get("what") == "library"):
        return "library"
    return "see" if call.tool == "see" else None


def newest_picture_answers[Call: ToolCall | ToolUse](
    calls: Iterable[Call],
) -> dict[PictureGroup, Call]:
    """The youngest visual answer in each group, from calls in conversation order."""
    newest: dict[PictureGroup, Call] = {}
    for call in calls:
        group = _group(call)
        if group is not None and call.pictures:
            newest[group] = call
    return newest


def fit(conversation: Sequence[Happened], *, most_pictures: int) -> list[Happened]:
    """Keep the latest library and media answers, then older pictures newest first."""
    newest = newest_picture_answers(each for each in conversation if isinstance(each, ToolUse))
    reserved: dict[str, int] = {}
    room = most_pictures
    library, look = newest.get("library"), newest.get("see")
    evidence = next(
        (
            each
            for each in reversed(conversation)
            if isinstance(each, StepFinished) and each.pictures
        ),
        None,
    )
    evidence_count = (
        min(len(evidence.pictures), max(0, room - int(library is not None) - int(look is not None)))
        if evidence is not None
        else 0
    )
    room -= evidence_count
    if look is not None:
        count = min(len(look.pictures), max(0, room - int(library is not None)))
        reserved[look.call_id] = count
        room -= count
    if library is not None:
        count = min(len(library.pictures), room)
        reserved[library.call_id] = count
        room -= count
    older_room = min(room, MOST_OLDER_PICTURES)

    kept: list[Happened] = []
    for each in reversed(conversation):
        if isinstance(each, StepFinished) and each.pictures:
            count = evidence_count if each is evidence else min(len(each.pictures), older_room)
            if each is not evidence:
                older_room -= count
            if count < len(each.pictures):
                each = each.model_copy(
                    update={
                        "pictures": each.pictures[:count],
                        "text": (
                            f"{each.text}\n{len(each.pictures) - count} of "
                            f"{len(each.pictures)} pictures from this note are no longer shown. "
                            "Call see_page to show the page and look through its library pictures."
                        ),
                    }
                )
        elif isinstance(each, ToolUse) and each.pictures:
            if each.call_id in reserved:
                count = reserved[each.call_id]
            else:
                count = min(len(each.pictures), older_room)
                older_room -= count
            if count < len(each.pictures):
                each = each.model_copy(
                    update={
                        "pictures": each.pictures[:count],
                        "result": (
                            f"{each.result}\n{len(each.pictures) - count} of "
                            f"{len(each.pictures)} pictures from this answer are no longer shown. "
                            f"{recovery_hint(each)}"
                        ),
                    }
                )
        kept.append(each)
    return kept[::-1]


def recovery_hint(call: ToolCall | ToolUse) -> str:
    """How the Producer can show a visual answer again after it loses its pictures."""
    if call.tool == "see":
        arguments = {name: value for name, value in call.arguments.items() if name != "why"}
        return f"Call see again with {json.dumps(arguments)} to show the pictures again."
    if _group(call) == "library":
        first = call.arguments.get("from_library_number") or 1
        return (
            f"Call see_page with from_library_number {first} to show this library range again. "
            "Start at the library number you need to see only later pictures."
        )
    return f"Call {call.tool} with the same arguments to show the pictures again."


def saved_answer(tool: str, text: str) -> str:
    """Update the directions in a saved answer when it is shown to the Producer again."""
    if tool == "look":
        text = re.sub(r"^look(?=[,:])", "Earlier media inspection", text)
        return text.replace("The look at ", "Earlier media inspection of ", 1)
    if tool == "make_picture":
        return re.sub(
            r"Look at it \(look, library_item (\d+)\)",
            r"Call see with what library_item and number \1",
            text,
        )
    if tool == "add_to_library":
        return text.replace(
            "Look at one first (look, library_item N)",
            "Call see on a library_item by its number",
        )
    if tool == "set_place":
        return re.sub(
            r'Look at it \(look, scene (\d+), what "place"\)',
            r'Use see with scene \1 and what "place"',
            text,
        )
    return text
