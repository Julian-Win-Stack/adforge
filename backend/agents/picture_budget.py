"""Keep the Producer's latest library and look in view within the image limit (#822)."""

import json
from collections.abc import Iterable, Sequence
from typing import Literal

from gateway.types import Happened, ToolUse

from .models import ToolCall

MOST_OLDER_PICTURES = 30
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
    """Keep the latest library, latest look, then older pictures newest first."""
    newest = newest_picture_answers(each for each in conversation if isinstance(each, ToolUse))
    reserved: dict[str, int] = {}
    room = most_pictures
    library, look = newest.get("library"), newest.get("see")
    if library is not None:
        count = min(len(library.pictures), max(0, room - int(look is not None)))
        reserved[library.call_id] = count
        room -= count
    if look is not None:
        count = min(len(look.pictures), room)
        reserved[look.call_id] = count
        room -= count
    older_room = min(room, MOST_OLDER_PICTURES)

    kept: list[Happened] = []
    for each in reversed(conversation):
        if isinstance(each, ToolUse) and each.pictures:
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
    if _group(call) == "library":
        first = call.arguments.get("from_library_number") or 1
        return (
            f"Call see_page with from_library_number {first} to show this library range again. "
            "Start at the library number you need to see only later pictures."
        )
    if call.tool == "see":
        arguments = {name: value for name, value in call.arguments.items() if name != "why"}
        return f"Call see again with {json.dumps(arguments)} to show the pictures again."
    return f"Call {call.tool} with the same arguments to show the pictures again."
