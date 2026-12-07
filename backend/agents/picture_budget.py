"""Picture page sizes and ways to reopen a Producer answer."""

import json
import re
from collections.abc import Iterable
from typing import Literal

from gateway.types import ToolUse
from jobs.clip_judge import MOST_PICTURES

from .models import ToolCall

# Bound each individual tool answer.
MOST_LIBRARY_SHEETS = MOST_PICTURES // 2
MOST_SEE_PICTURES = MOST_PICTURES - MOST_LIBRARY_SHEETS
PAGE_TOOLS = frozenset({"read_page", "use_photos", "see_page"})
SCENE_STEP_REFERENCE = "scene_step_"
_STEP_REFERENCE = re.compile(rf"{SCENE_STEP_REFERENCE}([0-9]{{1,19}})(?:_from_([0-9]{{1,19}}))?")
SYSTEM_NOTE_PICTURES = "system_note_"
type PictureGroup = Literal["library", "see", "recovery"]


def _group(call: ToolCall | ToolUse) -> PictureGroup | None:
    if call.tool in PAGE_TOOLS or (call.tool == "see" and call.arguments.get("what") == "library"):
        return "library"
    if call.tool == "read_earlier_call":
        return "recovery"
    return "see" if call.tool == "see" else None


def newest_picture_answers[Call: ToolCall | ToolUse](
    calls: Iterable[Call],
) -> dict[PictureGroup, Call]:
    """The youngest visual answer in each group, from calls in conversation order."""
    newest: dict[PictureGroup, Call] = {}
    for call in calls:
        group = _group(call)
        if (
            group is not None
            and call.pictures
            and not (isinstance(call, ToolCall) and call.pictures_hidden)
        ):
            newest[group] = call
    return newest


def scene_step_page(reference: object) -> tuple[int, int] | None:
    """Read the scene step id and first picture number from a result's recovery reference."""
    if isinstance(reference, str) and (match := _STEP_REFERENCE.fullmatch(reference)):
        step_id, first = int(match[1]), int(match[2] or 1)
        if step_id >= 1 and first >= 1:
            return step_id, first
    return None


def step_recovery_hint(step_id: int, *, first: int = 1) -> str:
    reference = f"{SCENE_STEP_REFERENCE}{step_id}"
    if first > 1:
        reference += f"_from_{first}"
    return (
        f'Call read_earlier_call with call_id "{reference}" '
        "to see the pictures from this step again."
    )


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
    return saved_pictures_hint(call.call_id)


def saved_pictures_hint(call_id: str) -> str:
    return f"Call read_earlier_call with call id {call_id} to show the pictures again."


def marked_fixes_hint(message: int, *, fix: int | None = None) -> str:
    selection = f" and fix_number {fix}" if fix is not None else ""
    return (
        f'Call see with what "marked_fixes" and number {message}{selection} '
        "to show the marked pictures again."
    )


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
