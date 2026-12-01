"""Keep the Producer's latest library and look in view within the image limit (#822)."""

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
    for answer in (newest.get("library"), newest.get("see")):
        if answer is not None:
            count = min(len(answer.pictures), room)
            reserved[answer.call_id] = count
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
                        "result": f"{each.result}\n{_not_shown(each)}",
                    }
                )
        kept.append(each)
    return kept[::-1]


def _not_shown(call: ToolUse) -> str:
    how = (
        "Call see_page to show the current library again."
        if call.tool in PAGE_TOOLS
        else f"Call {call.tool} again to show them."
    )
    return f"Some pictures from this answer are not shown any more. {how}"
