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

# A pinned shot moves the camera between the starting picture and its crop.
ClipMove = Literal["action", "pull back", "push in"]
StillShot = Literal["not a still shot", "pull back", "push in"]
NOT_STILL: StillShot = "not a still shot"
PULL_BACK: StillShot = "pull back"
PUSH_IN: StillShot = "push in"
STILL_SHOT_CAMERA: dict[StillShot, str] = {
    NOT_STILL: "",
    PULL_BACK: "The camera pulls back from a close view of the product to the whole scene "
    "of the last frame.",
    PUSH_IN: "The camera pushes in from the whole scene to a close view of the detail "
    "in the last frame.",
}
PRODUCT_STAYS_STILL = "The product stays still and keeps its exact shape."
_PLACED_MOTION = re.compile(
    r"\b(?:light|lighting|sunlight|shadow|shadows|reflection|reflections|glint|glints|"
    r"glare|background|backdrop|behind|in the distance)\b",
    re.IGNORECASE,
)
_MOVING_PRODUCT = re.compile(
    r"\b(?:product|item)\s+(?:(?:itself|visibly|slowly)\s+)?"
    r"(?:moves?|turns?|opens?|lifts?|slides?|tilts?|rotates?|falls?)\b|"
    r"\b(?:lifts?|moves?|turns?|opens?|slides?|tilts?|rotates?|picks? up)\s+(?:the\s+)?"
    r"(?:product|item)\b",
    re.IGNORECASE,
)
_FOREGROUND_ACTOR = re.compile(
    r"\b(?:hands?|fingers?|person|people|arms?)\s+(?:\w+ly\s+)?"
    r"(?:lifts?|reaches?|touches?|holds?|grabs?|picks? up)\b",
    re.IGNORECASE,
)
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


def product_clip_direction(move: ClipMove, event: str) -> str:
    """Direct the product and the movement around it with the same pinned frame choices."""
    area = "Movement in the light or background" if move != "action" else "Visible event"
    event = event.strip()
    if event and not event.endswith((".", "!", "?")):
        event += "."
    action = f"{area}: {event}" if event else ""
    return " ".join(part for part in (PRODUCT_STAYS_STILL, action) if part)


def pinned_product_motion(event: str) -> bool:
    return bool(
        _PLACED_MOTION.search(event)
        and not _MOVING_PRODUCT.search(event)
        and not _FOREGROUND_ACTOR.search(event)
    )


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


CameraTerm = Literal[
    "Push In",
    "Pull Out",
    "Pan Left",
    "Pan Right",
    "Tilt Up",
    "Tilt Down",
    "Arc Shot",
    "Tracking Shot",
    "Crane Up",
    "Handheld",
    "Shake Slightly",
    "Static Shot",
]
CameraSize = Literal["small", "medium", "large"]
PINNED_CAMERA: dict[ClipMove, tuple[CameraTerm, str, str]] = {
    "push in": ("Push In", "the whole scene", "a close view of the detail in the last frame"),
    "pull back": ("Pull Out", "a close view of the product", "the whole scene of the last frame"),
}
ONE_SHOT = "One continuous shot, no cuts."
SHOT_LABEL = "[Shot 1]"


def camera_sentence(term: str, start: str, end: str, size: str) -> str:
    """The camera move in the video model's own words: term, start and end framing, size."""
    start, end = start.strip().rstrip("."), end.strip().rstrip(".")
    framing = f" from {start} to {end}" if start and end else f" to {end}" if end else ""
    return f"[{term}]{framing}, {size} amplitude."


def pinned_camera(move: ClipMove, start: str = "", end: str = "", size: str = "") -> str:
    """A pinned push in or pull back, written the same way as any other camera move."""
    term, default_start, default_end = PINNED_CAMERA[move]
    return camera_sentence(term, start or default_start, end or default_end, size or "medium")


PINNED_CAMERA_PACE = (
    "The camera is already moving in the first frame. Spread the camera move evenly over "
    "the whole clip so it reaches the last frame only at the end."
)


def _sound_list(text: str) -> str:
    text = " ".join(text.split()).rstrip(".!? ")
    return text[0].lower() + text[1:] if text[:1].isupper() and not text[1:2].isupper() else text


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
    pinned: bool = False,
    camera: str = "",
    actions: str = "",
    keep: str = "",
    look: str = "",
) -> str:
    """Build the clip request in the video model's three labeled parts from the form's boxes.

    Part 1 follows the order the model's own agent writes: who and what is in frame, the
    camera move, one continuous shot, the actions in time order, what must not change, and
    the ad's look sentence last. Part 2 holds the sounds; part 3 is N/A because the music is
    added in the join.
    """
    words = presenter_words(gender)
    if not line:
        speech = ""
    elif on_camera:
        voice = voice_words.strip().rstrip(".")
        subject = speaker_description or words.subject.capitalize()
        speech = (
            f"{subject} is the only person speaking and says with {voice}: <d>[English] {line}</d> "
            if speaker_description
            else f"{subject} says with {voice}: <d>[English] {line}</d> "
        ) + words.render(LIP_SYNC_LINE)
    else:
        voice = voice_words.strip().rstrip(".")
        speech = f"Off camera, the presenter says with {voice}: <d>[English] {line}</d>"
    look = " ".join(look.split())
    if look and not look.endswith((".", "!", "?")):
        look += "."
    description_part = " ".join(
        part
        for part in (
            SHOT_LABEL,
            description.strip(),
            camera.strip(),
            PINNED_CAMERA_PACE if pinned else "",
            ONE_SHOT,
            actions.strip(),
            speech,
            keep.strip(),
            REFERENCE_END if has_end else REFERENCE_START if has_start else "",
            PRODUCT_DESIGN_LINE,
            look,
        )
        if part
    )
    sound = _sound_list(sounds) or "quiet room tone"
    if not line:
        soundscape = f"{sound}, {NO_SILENT_VOCALS}"
    elif on_camera:
        soundscape = f"{sound}, the speaker's voice close to the phone mic."
    else:
        soundscape = f"{sound}, the presenter's voice off camera."
    return (
        f"integrated_multimodal_description: {description_part}\n"
        f"overall_soundscape: {soundscape}\n"
        "non_diegetic_music: N/A"
    )
