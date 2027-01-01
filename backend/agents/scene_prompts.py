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
ONE_SHOT = "One continuous shot, no cuts."
ON_CAMERA_VOICE = "the speaker's voice close to the phone mic."
OFF_CAMERA_VOICE = "the presenter's voice off camera."
_SHOT_PREFIX = "integrated_multimodal_description: [Shot 1]"
_SOUNDSCAPE_PREFIX = "overall_soundscape: "
_MUSIC_PART = "non_diegetic_music: N/A"

# A pinned shot moves the camera between the starting picture and its crop.
PinnedMove = Literal["pull back", "push in"]
ClipMove = Literal["action", PinnedMove]
StillShot = Literal["not a still shot", "pull back", "push in"]
NOT_STILL: StillShot = "not a still shot"
PULL_BACK: Literal["pull back"] = "pull back"
PUSH_IN: Literal["push in"] = "push in"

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
_PINNED_FRAMINGS: dict[PinnedMove, tuple[CameraTerm, str, str]] = {
    PULL_BACK: ("Pull Out", "a close view of the product", "the whole scene of the last frame"),
    PUSH_IN: ("Push In", "the whole scene", "a close view of the detail in the last frame"),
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


VISIBLE_EVENT = "Visible event"
BEHIND_THE_PRODUCT = "Movement in the light or background"


def product_clip_direction(move: ClipMove, event: str, *, alone: bool = True) -> str:
    """Describe what stays fixed on a product shot and what moves around it. `alone` is a shot
    with no person or hand in it, whose pinned move allows movement only behind the product."""
    if not (event := event.strip()):
        return PRODUCT_STAYS_STILL
    behind = alone and move != "action"
    area = BEHIND_THE_PRODUCT if behind else VISIBLE_EVENT
    punctuation = "" if event.endswith((".", "!", "?")) else "."
    return f"{PRODUCT_STAYS_STILL} {area}: {event}{punctuation}"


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


def edit_prompt(edit: PictureEdit, picture_jobs: Sequence[str], look: str = "") -> str:
    """Image 1 is the picture being edited; reference jobs start with Image 2. `look` is the
    line code adds on the product's look (jobs.product_look), after the edit's own words."""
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
                look,
                *map(_box, picture_jobs),
                PRODUCT_DESIGN_LINE,
            ],
        )
    )


def _off_camera_voice(line: str, voice_words: str) -> str:
    return (
        f"Off camera, the presenter says with {voice_words.strip().rstrip('.')}: "
        f"<d>[English] {line}</d>"
    )


PINNED_CAMERA_PACE = (
    "The camera is already moving in the first frame. Spread the camera move evenly over "
    "the whole clip so it reaches the last frame only at the end."
)


def _framing(words: str) -> str:
    return words.strip().rstrip(".").rstrip()


def camera_sentence(term: CameraTerm, start: str, end: str, size: CameraSize) -> str:
    start, end = _framing(start), _framing(end)
    if not start or not end:
        return ""
    return f"[{term}] from {start} to {end}, {size} amplitude."


def pinned_camera(
    move: PinnedMove, start: str = "", end: str = "", size: CameraSize = "medium"
) -> str:
    term, default_start, default_end = _PINNED_FRAMINGS[move]
    return camera_sentence(
        term, _framing(start) or default_start, _framing(end) or default_end, size
    )


def is_labeled_video_prompt(prompt: str) -> bool:
    parts = prompt.splitlines()
    return (
        len(parts) == 3
        and parts[0].startswith(f"{_SHOT_PREFIX} ")
        and parts[1].startswith(_SOUNDSCAPE_PREFIX)
        and parts[2] == _MUSIC_PART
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
    pinned: bool = False,
    camera: str = "",
    actions: str = "",
    keep: str = "",
    look: str = "",
) -> str:
    """Build the video model's labeled shot, soundscape and music parts."""
    words = presenter_words(gender)
    if not line:
        speech = ""
        voice_in_soundscape = NO_SILENT_VOCALS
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
        voice_in_soundscape = ON_CAMERA_VOICE
    else:
        speech = _off_camera_voice(line, voice_words)
        voice_in_soundscape = OFF_CAMERA_VOICE
    parts = (
        description,
        camera,
        PINNED_CAMERA_PACE if pinned else "",
        ONE_SHOT,
        actions,
        speech,
        keep,
        REFERENCE_END if has_end else REFERENCE_START if has_start else "",
        PRODUCT_DESIGN_LINE,
        look,
    )
    shot = " ".join(piece.strip() for piece in "\n".join(parts).splitlines() if piece.strip())
    sound = " ".join(sounds.split()).rstrip(".!?, ")
    if not sound or NOT_NEEDED.match(sound):
        sound = "quiet room tone"
    return (
        f"{_SHOT_PREFIX} {shot}\n{_SOUNDSCAPE_PREFIX}{sound}, {voice_in_soundscape}\n{_MUSIC_PART}"
    )
