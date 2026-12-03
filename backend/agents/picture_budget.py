"""Keep the Producer's latest library and media in view within the image limit."""

import json
import re
from collections.abc import Collection, Iterable, Sequence
from typing import Literal

from gateway.types import Happened, Said, Shown, StepFinished, ToolUse
from jobs.clip_judge import MOST_PICTURES

from .models import ToolCall

MOST_OLDER_PICTURES = 30
# Each fresh answer fits beside the other at the model's image limit.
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


def _is_step_recovery(call: ToolCall | ToolUse) -> bool:
    return (
        call.tool == "read_earlier_call"
        and scene_step_page(call.arguments.get("call_id")) is not None
    )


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


def fit(
    conversation: Sequence[Happened],
    *,
    most_pictures: int,
    fresh_scene_step_ids: Collection[int] = (),
    fresh_marked_messages: Collection[int] = (),
) -> list[Happened]:
    """Keep new marked fixes and scene results in reach, then the latest visual answers."""
    newest = newest_picture_answers(each for each in conversation if isinstance(each, ToolUse))
    reserved: dict[str, int] = {}
    room = most_pictures
    scene_pictures: dict[int, list[Shown]] = {}
    marked_pictures: dict[int, list[Shown]] = {}
    seen: set[str] = set()
    for each in reversed(conversation):
        if isinstance(each, Said) and each.marked_message in fresh_marked_messages:
            assert each.marked_message is not None
            pictures = _fresh_marked_pictures(each.pictures, room)
            marked_pictures[each.marked_message] = pictures
            room -= len(pictures)
    for each in reversed(conversation):
        if not isinstance(each, StepFinished) or each.scene_step_id not in fresh_scene_step_ids:
            continue
        assert each.scene_step_id is not None
        kept_pictures: list[Shown] = []
        for picture in each.pictures:
            if room and picture.key not in seen:
                kept_pictures.append(picture)
                seen.add(picture.key)
                room -= 1
        scene_pictures[each.scene_step_id] = kept_pictures

    library, look, recovered = newest.get("library"), newest.get("see"), newest.get("recovery")
    evidence = next(
        (
            each
            for each in reversed(conversation)
            if isinstance(each, StepFinished) and each.pictures and each.scene_step_id is None
        ),
        None,
    )
    if recovered is not None:
        # Keep a requested scene page together when older pictures compete with it.
        others = (
            0
            if _is_step_recovery(recovered)
            else sum(each is not None for each in (library, look, evidence))
        )
        count = min(len(recovered.pictures), max(0, room - others))
        reserved[recovered.call_id] = count
        room -= count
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
        if isinstance(each, Said) and each.pictures and each.marked_message is not None:
            shown = marked_pictures.get(each.marked_message)
            if shown is None:
                shown = each.pictures[:older_room]
                older_room -= len(shown)
            if len(shown) < len(each.pictures):
                each = each.model_copy(
                    update={
                        "pictures": shown,
                        "text": (
                            f"{each.text}\n{len(each.pictures) - len(shown)} of "
                            f"{len(each.pictures)} "
                            "pictures from these marks are no longer shown. "
                            f"{marked_fixes_hint(each.marked_message)}"
                        ),
                    }
                )
        elif isinstance(each, StepFinished) and each.pictures:
            step_id = each.scene_step_id
            if step_id is not None and step_id in scene_pictures:
                pictures = scene_pictures[step_id]
            elif each is evidence:
                pictures = each.pictures[:evidence_count]
            else:
                count = min(len(each.pictures), older_room)
                older_room -= count
                pictures = each.pictures[:count]
            if len(pictures) < len(each.pictures):
                hint = (
                    step_recovery_hint(step_id)
                    if step_id is not None
                    else "Call see_page to show the page and look through its library pictures."
                )
                each = each.model_copy(
                    update={
                        "pictures": pictures,
                        "text": (
                            f"{each.text}\n{len(each.pictures) - len(pictures)} of "
                            f"{len(each.pictures)} pictures from this note are no longer shown. "
                            f"{hint}"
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


def _fresh_marked_pictures(pictures: list[Shown], room: int) -> list[Shown]:
    """Keep a whole frame per fix first, then fill remaining space in display order."""
    if len(pictures) <= room:
        return pictures
    primary: dict[str, int] = {}
    for index, picture in enumerate(pictures):
        # The producer's labels group the whole frame, close-ups and owner's photos
        # under the same `Fix N` prefix. The whole frame, when ready, is first.
        primary.setdefault(picture.label.partition(":")[0], index)
    keep = set(list(primary.values())[:room])
    for index in range(len(pictures)):
        if len(keep) == room:
            break
        keep.add(index)
    return [picture for index, picture in enumerate(pictures) if index in keep]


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
