"""Code-owned parts of the prompts sent for scene pictures and clips."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from jobs.presenter_words import presenter_words

PRODUCT_DESIGN_LINE = "Do not alter the product design."
LIP_SYNC_LINE = "Her mouth moves in sync with every word."
REFERENCE_START = "The clip starts exactly like Image 1."
REFERENCE_END = "Image 1 is the first frame and Image 2 is the last frame."
BROLL_SOUND = "Sound: room tone, the action's sounds and the presenter's voice. No music."

# A planned still shot is filmed as a small camera move between the starting picture and a
# crop of it (agents/scene_agent/still_shot.py). Code's line says only the camera moves.
ClipMove = Literal["action", "pull back", "push in"]
StillShot = Literal["not a still shot", "pull back", "push in"]
NOT_STILL: StillShot = "not a still shot"
PULL_BACK: StillShot = "pull back"
PUSH_IN: StillShot = "push in"
_NOTHING_ELSE_MOVES = (
    "The product and everything around it are part of the fixed scene and stay exactly where "
    "they are; nothing opens, slides, turns or lifts."
)
STILL_SHOT_CAMERA: dict[StillShot, str] = {
    NOT_STILL: "",
    PULL_BACK: "Only the camera moves: it pulls back from a close view of the product to the "
    "whole scene of the last frame. " + _NOTHING_ELSE_MOVES,
    PUSH_IN: "Only the camera moves: it pushes in from the whole scene to a close view of the "
    "detail in the last frame. " + _NOTHING_ELSE_MOVES,
}
NOT_NEEDED = re.compile(r"^\s*not needed( here)?\s*\.?\s*$", re.IGNORECASE)
QUOTED_TEXT = re.compile(r'"[^"]+"|“[^”]+”|(?<!\w)\'.+?\'(?!\w)|(?<!\w)‘.+?’(?!\w)', re.DOTALL)


def has_quoted_text(text: str) -> bool:
    """Quotation pairs hold extra speech; apostrophes within words do not."""
    return QUOTED_TEXT.search(text) is not None


def _box(text: str) -> str:
    """A box's words as they go into the prompt; nothing for one that isn't needed."""
    text = " ".join(text.split())
    if not text or NOT_NEEDED.match(text):
        return ""
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else f"{text}."


@dataclass(frozen=True)
class PictureEdit:
    """The intended change and the parts of the frame that must stay in place."""

    change: str
    keep: list[str]


NO_SILENT_VOCALS = "no speech, murmurs, or vocal sounds."


def edit_prompt(edit: PictureEdit, picture_jobs: Sequence[str]) -> str:
    """Image 1 is the picture being edited; reference jobs start with Image 2."""
    keep = "; ".join(
        item.strip().rstrip(".")
        for item in edit.keep
        if item.strip() and not NOT_NEEDED.match(item)
    )
    return " ".join(
        filter(
            None,
            [
                f"Edit image 1. Keep {keep} exactly the same." if keep else "Edit image 1.",
                f"Change only this: {_box(edit.change)}" if _box(edit.change) else "",
                "Keep everything else as it is in image 1.",
                *map(_box, picture_jobs),
                PRODUCT_DESIGN_LINE,
            ],
        )
    )


def _off_camera_voice(line: str, voice_words: str) -> str:
    return (
        f"Off camera, the presenter says with {voice_words.strip().rstrip('.')}: "
        f"<d>[English] {line}</d> {BROLL_SOUND}"
    )


def prose_video_prompt(
    description: str,
    sounds: str,
    *,
    line: str,
    on_camera: bool,
    voice_words: str,
    gender: str,
    speaker_description: str = "",
    has_end: bool = False,
    has_start: bool = True,
) -> str:
    """Keep the agent's prose and add the video model's reference, product and speech lines."""
    words = presenter_words(gender)
    if not line:
        speech = NO_SILENT_VOCALS
    elif on_camera:
        voice = voice_words.strip().rstrip(".")
        subject = words.subject.capitalize()
        if speaker_description:
            subject = speaker_description
        speech = (
            f"{subject} is the only person speaking and says with {voice}: <d>[English] {line}</d> "
            if speaker_description
            else f"{subject} says with {voice}: <d>[English] {line}</d> "
        ) + words.render(LIP_SYNC_LINE)
    else:
        speech = _off_camera_voice(line, voice_words)
    sound = _box(sounds) or "Quiet room tone."
    return " ".join(
        part
        for part in (
            description.strip(),
            REFERENCE_END if has_end else REFERENCE_START if has_start else "",
            PRODUCT_DESIGN_LINE,
            f"Sound: {sound}",
            speech,
            "No music." if not line or on_camera else "",
        )
        if part
    )
