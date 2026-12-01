"""Read scene tool calls saved under earlier rules."""

import re
from typing import Any

from .lifecycle import CLIP_LIMIT_REACHED

_PICTURE_TOOLS = {
    "draw_starting_picture",
    "edit_starting_picture",
    "make_end_picture",
    "draw_silent_picture",
    "use_real_photo",
}
_PICTURE_BUDGET = r"starting pictures \d+ of \d+, end pictures \d+ of \d+"
_TRIES = rf"\nUsed in this run: {_PICTURE_BUDGET}, clips \d+ of \d+\."
_PICTURE_STEPS = re.compile(
    r"\nA picture failed its check\. Fix it by what fails, and before you give up, "
    r"work down these steps:\n1\. From the first failed picture[^\n]*"
    r"\n2\. The action can't physically happen[^\n]*"
    r"\nA B-roll scene never films a failed starting or end picture[^\n]*"
    rf"(?={_TRIES})"
)
_PICTURE_REFUSAL = re.compile(
    r"^(Refused: All \d+ (?:starting|end)-picture tries of this run have been used\. )"
    r"(?:A B-roll scene never films a failed picture: change the scene with the ladder "
    r"for new picture tries, or film a passed picture\.|"
    r"This run can't get more picture tries \(\d+ of each kind at most\): "
    r"film a passed picture or carry on down the ladder\.) "
    r"(?:Starting|End) pictures have their own tries\. Nothing was done\.$"
)
_FILM_PICTURE_REFUSAL = re.compile(
    r"Refused: (?:A B-roll scene cannot film a failed picture\.|"
    r"A B-roll scene never films a failed picture: change the scene with the ladder\.|"
    r"Choose picture or closest_picture, not both\.|"
    r"Film only after the selected starting picture has passed its check or gone unchecked\.|"
    r"Choose a failed picture only after all \d+ starting pictures of this run failed the check\.|"
    r"Say why this failed picture is the closest to the product photos\.|"
    r"Name a failed starting picture from this scene's current run\.|"
    r"The end picture failed its check; make it again before filming\. "
    r"Only after all \d+ end-picture tries are used may a talking scene film with the last "
    r"failed end picture\. Starting-picture tries do not use that budget\.) Nothing was done\."
)
_CLIP_STEPS = re.compile(
    r"\nFix it by where the clip first goes wrong\.[^\n]*"
    r"\nIf it keeps failing, work down these steps before you give up:"
    r"\n3\. The movement fails:[^\n]*"
    r"\n4\. Still failing:[^\n]*"
    r"\n5\. Still failing: switch the scene to a talking scene with change_scene\.[^\n]*"
    r"(?=\nIt fails\.)"
)
_CLIP_REMINDER = re.compile(
    r"\nClips the judge failed in this run: \d+\. Where did this one first go wrong\? "
    r"In the first frame: draw a new starting picture\. At the end: make an end picture\. "
    rf"During the move: take step [345] now: [^\n]*(?={_TRIES})"
)
_TALKING_SWITCH = (
    r"All \d+ clips of this run are used and none passed\. The run stays open for one more "
    r"step: switch the scene to talking with change_scene \(step 5\), which gets "
    r"2 clips of its own, or give up\."
)
_BACK_TO_TALKING = (
    r"This run's B-roll clips are used; its other clips are the talking scene's: "
    r"switch back to talking with change_scene, or give up\."
)
_PICTURE_TOP_UP = re.compile(
    r" (?:The changed scene gets \d+ new (?:starting|end)-picture tr(?:y|ies)"
    r"(?: and \d+ new (?:starting|end)-picture tr(?:y|ies))?|"
    r"No new picture tries: a run has \d+ of each kind at most)"
    rf"\. Used in this run: {_PICTURE_BUDGET}\."
)
_NO_TALKING_PICTURES = (
    " This run has no starting-picture tries left, so the talking scene can't draw a "
    "picture to film its clips: give up (step 6)."
)
_REAL_PHOTO_SWITCH = " The scene is an AI scene now: draw it with draw_silent_picture."
_REAL_PHOTO_CHECK_SWITCH = (
    r"\nlibrary item \d+ can't start the scene: its picture failed its check twice\."
)


def tool_result(tool: str, result: str) -> str:
    """Remove retired instructions while replaying an otherwise unchanged saved result."""
    if tool in _PICTURE_TOOLS:
        result = _PICTURE_STEPS.sub("", result)
        if tool == "use_real_photo":
            if result.startswith("Refused: library item "):
                result = result.replace(
                    f"{_REAL_PHOTO_SWITCH} Nothing was done.", " Nothing was done."
                )
            else:
                without_switch = result.removesuffix("\n" + _REAL_PHOTO_SWITCH.lstrip())
                if without_switch == result:
                    without_switch = result.removesuffix(_REAL_PHOTO_SWITCH)
                    result = re.sub(rf"{_REAL_PHOTO_CHECK_SWITCH}\Z", "", without_switch)
                else:
                    result = without_switch
        return _PICTURE_REFUSAL.sub(
            r"\1Film a usable picture you already have, or report that you could not make "
            "the scene. Nothing was done.",
            result,
        )
    if tool in {"film", "film_silent"}:
        if re.fullmatch(
            rf"Refused: (?:{_TALKING_SWITCH}|{_BACK_TO_TALKING}) Nothing was done\.", result
        ):
            return f"Refused: {CLIP_LIMIT_REACHED} Nothing was done."
        if _FILM_PICTURE_REFUSAL.fullmatch(result):
            return "Refused: Earlier picture-check rules blocked this attempt. Nothing was done."
        result = _CLIP_STEPS.sub("", result)
        result = _CLIP_REMINDER.sub("", result)
        return re.sub(rf"\n(?:{_TALKING_SWITCH}|{_BACK_TO_TALKING})\Z", "", result)
    if tool == "change_scene" and result.startswith("The scene row changed:"):
        return _PICTURE_TOP_UP.sub("", result.removesuffix(_NO_TALKING_PICTURES))
    if tool == "hand_back" and result == (
        "Refused: this early hand-back is only before drawing or filming; use give_up "
        "after the ladder. Nothing was done."
    ):
        return (
            "Refused: this early hand-back is only before drawing or filming. "
            "Use give_up if you could not make the scene. Nothing was done."
        )
    return result


def tool_arguments(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Use the ordinary picture selector for a saved call with a closest-picture choice."""
    if tool != "film" or not {"closest_picture", "reason"}.intersection(arguments):
        return arguments
    current = arguments.copy()
    closest = current.pop("closest_picture", None)
    current.pop("reason", None)
    if closest is not None and current.get("picture") is None:
        current["picture"] = closest
    return current
