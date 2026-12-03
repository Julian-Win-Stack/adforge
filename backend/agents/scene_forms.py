"""Pure scene forms and Creatify prompt assembly. No model calls or stored state."""

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from jobs.picture_rules import OPEN_RULE, SIDE_RULE
from jobs.presenter_words import presenter_words

PRODUCT_DESIGN_LINE = "Do not alter the product design."
LIP_SYNC_LINE = "Her mouth moves in sync with every word."
REFERENCE_START = "The clip starts exactly like Image 1."
REFERENCE_END = "Image 1 is the first frame and Image 2 is the last frame."
BROLL_SOUND = "Sound: room tone, the action's sounds and the presenter's voice. No music."

# A planned still shot is filmed as a small camera move between the starting picture and a
# crop of it (agents/scene_agent/still_shot.py). Code's line says only the camera moves.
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
# Show the scene agent the code-owned lines so its boxes don't contradict them.
CODE_LINES = (
    "Code adds these fixed lines to the video prompt. Never write against them. "
    'Talking speech: "She talks straight to the lens, [delivery], and says with '
    f'[voice words]: <d>[English] [line]</d> {LIP_SYNC_LINE}" '
    'Talking sound: "Sound: room tone, [sounds], her clear close voice. No music." '
    'B-roll speech and sound: "Off camera, the presenter says with [voice words]: '
    f'<d>[English] [line]</d> {BROLL_SOUND}" '
    f'With a page-video reference: "{REFERENCE_START}" '
    f'With an end picture as well: "{REFERENCE_END}" '
    'A planned still shot also gets: "Only the camera moves ... '
    'nothing opens, slides, turns or lifts."'
)

BROLL_CODE_LINES = (
    "Code supplies the line as an off-camera voice and adds room tone without music. "
    "In a planned still shot, only the camera moves."
)
NO_CLIP_SPEECH = "Sound: none. No speech."

NOT_NEEDED = re.compile(r"^\s*not needed( here)?\s*\.?\s*$", re.IGNORECASE)
QUOTED_TEXT = re.compile(r'"[^"]+"|“[^”]+”|(?<!\w)\'.+?\'(?!\w)|(?<!\w)‘.+?’(?!\w)', re.DOTALL)


def has_quoted_text(text: str) -> bool:
    """Quotation pairs hold extra speech; apostrophes within words do not."""
    return QUOTED_TEXT.search(text) is not None


ANYTHING_ELSE = (
    "Anything the boxes above don't cover that this picture needs, in plain words; else "
    '"not needed here". Use it only for what no box holds, never to repeat a box. A made-up '
    'example: "steam rises from the cup at the left edge of the frame".'
)


def _box(text: str) -> str:
    """A box's words as they go into the prompt; nothing for one that isn't needed."""
    text = " ".join(text.split())
    if not text or NOT_NEEDED.match(text):
        return ""
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else f"{text}."


class Thing(BaseModel):
    """One thing the clip shows, from start to end."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(
        description="The thing: the product, one of its parts, what is inside it, a result."
    )
    when: Literal["at the start", "shows up later"] = Field(
        description="Whether it is in the starting picture, or only shows up as the clip goes on."
    )
    looks_from: str = Field(description="The reference for what it looks like.")


class PictureForm(BaseModel):
    """Draw this scene's starting picture. Code joins the reference pictures' job lines
    and your boxes; a separate check reports what it finds. Write "not needed here" where
    a box doesn't apply."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    everything_shown: list[Thing] = Field(description="What the clip shows from start to end.")
    camera: str = Field(description="The camera position, angle and framing.")
    person_and_room: str = Field(description="Any person in the scene and the setting.")
    pose: str = Field(description=f"The pose and grip. {SIDE_RULE} {OPEN_RULE}")
    inside: str = Field(description="What is visible inside the product or in use with it.")
    size: str = Field(description="The product's size in the frame.")
    moment: str = Field(description="The moment of the action shown in the picture.")
    light: str = Field(description="The light in the picture.")
    bodies: str = Field(description="The parts of any person's body that are visible.")
    anything_else: str = Field(description=ANYTHING_ELSE)


class EditForm(BaseModel):
    """Edit the newest starting picture by changing one thing and keeping everything else.
    Code sends it as image 1, followed by the selected reference photos. Use an edit when
    one part is wrong. Draw again when more than one part is wrong."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    anything_else: str = Field(description=ANYTHING_ELSE)
    keep: list[str] = Field(description="Name what stays exactly the same.")
    change: str = Field(description="The one change, and what that part becomes.")


class VideoForm(BaseModel):
    """Describe the clip in these boxes. Code joins them in order and supplies the spoken
    line and voice. Never write or change spoken words in a box. Write "not needed here"
    where a box doesn't apply."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    shot_size: str = Field(description="The opening shot description and framing.")
    frame_shows: str = Field(description="What appears in the starting frame.")
    product: str = Field(description="The product's appearance.")
    camera: str = Field(description=f"What the camera does. {SIDE_RULE}")
    beats: list[str] = Field(
        description='What happens in order. Code joins the beats with "then". '
        "A planned still shot has no hand or product move: its beat is the camera's "
        "pull back or push in, set with still_shot on film; never write that nothing moves."
    )
    shows_up_later: str = Field(description="What appears as the clip goes on.")
    small_life: str = Field(description="Any incidental movement in the scene.")
    delivery: str = Field(
        default="not needed here", description="How the line is spoken on camera."
    )
    feeling: str = Field(default="not needed here", description="The on-camera expression.")
    product_move: str = Field(
        default="not needed here", description="Any product movement while speaking on camera."
    )
    sounds: str = Field(
        default="not needed here", description="Any additional sounds in an on-camera clip."
    )
    video_for: str = Field(
        default="not needed here", description="How any page-video reference informs the clip."
    )
    after_last_word: str = Field(
        default="not needed here", description="What happens after the last spoken word."
    )
    lock_line: str = Field(description="Any final continuity direction for the clip.")
    anything_else: str = Field(
        description="Anything the other boxes don't cover that this clip needs. Use it only for "
        'what no box holds, never to repeat a box. Otherwise write "not needed here".'
    )


def picture_prompt(form: PictureForm, picture_jobs: Sequence[str]) -> str:
    """Jobs are already labelled in the same order as the pictures being sent."""
    boxes = (
        form.camera,
        form.person_and_room,
        form.pose,
        form.inside,
        form.size,
        form.moment,
        form.light,
        form.bodies,
        form.anything_else,
    )
    return " ".join(filter(None, map(_box, (*picture_jobs, *boxes))))


def edit_prompt(form: EditForm, picture_jobs: Sequence[str]) -> str:
    """Image 1 is the picture being edited; reference jobs start with Image 2."""
    keep = "; ".join(
        item.strip().rstrip(".")
        for item in form.keep
        if item.strip() and not NOT_NEEDED.match(item)
    )
    return " ".join(
        filter(
            None,
            [
                f"Edit image 1. Keep {keep} exactly the same." if keep else "Edit image 1.",
                f"Change only this: {_box(form.change)}" if _box(form.change) else "",
                "Keep everything else as it is in image 1.",
                *map(_box, picture_jobs),
                _box(form.anything_else),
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
    has_end: bool = False,
    speaker_description: str = "",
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


def video_prompt(
    form: VideoForm,
    *,
    reference_mode: bool = False,
    end_picture: bool = False,
    line: str,
    voice_words: str = "",
    kind: str = "broll",
    gender: str = "",
    still_shot: StillShot = NOT_STILL,
    speech: bool = True,
) -> str:
    """Join the agent's boxes with the code-owned speech, reference and sound lines."""
    words = presenter_words(gender)
    cleaned = [
        re.sub(r"^(and )?then\s+", "", beat.strip().rstrip("."), flags=re.IGNORECASE)
        for beat in form.beats
        if beat.strip() and not NOT_NEEDED.match(beat)
    ]
    # Each beat after the first goes on the sentence: "..., then the hand lifts it".
    beats = ", then ".join([*cleaned[:1], *(beat[:1].lower() + beat[1:] for beat in cleaned[1:])])
    after_last_word = ""
    talking = []
    if not speech:
        sound = NO_CLIP_SPEECH
    elif kind == "talking":
        delivery = _box(form.delivery).rstrip(".")
        delivery = delivery[:1].lower() + delivery[1:]
        sounds = _box(form.sounds).rstrip(".")
        sounds = sounds[:1].lower() + sounds[1:]
        talking = [
            f"{words.subject.capitalize()} talks straight to the lens"
            f"{', ' + delivery if delivery else ''}, and says "
            f"with {voice_words.strip().rstrip('.')}: <d>[English] {line}</d> "
            + words.render(LIP_SYNC_LINE),
            _box(form.product_move),
            _box(form.feeling),
        ]
        sound = (
            f"Sound: room tone{', ' + sounds if sounds else ''}, "
            f"{words.possessive} clear close voice. No music."
        )
    else:
        sound = _off_camera_voice(line, voice_words)
    action = form.after_last_word.strip()
    if speech and _box(action):
        after_last_word = _box("After the last word, " + action[:1].lower() + action[1:])
    parts = [
        _box(form.shot_size),
        _box(form.frame_shows),
        _box(form.product),
        _box(form.camera),
        STILL_SHOT_CAMERA[still_shot],
        _box(beats),
        _box(form.shows_up_later),
        _box(form.small_life),
        _box(form.anything_else),
        *talking,
        after_last_word,
        _box(form.video_for) if reference_mode else "",
        REFERENCE_START if reference_mode else "",
        REFERENCE_END if reference_mode and end_picture else "",
        _box(form.lock_line),
        sound,
    ]
    return " ".join(filter(None, parts))


# A crop is used only for an explicitly pinned zoom.
SilentMove = Literal["push in", "pull back", "action"]


class SilentPictureForm(BaseModel):
    """A silent scene's AI-made starting picture, box by box. Code puts each picked photo's
    job first, then joins your boxes in this order. The picture is drawn tall.
    Write "not needed here" for a box that doesn't apply."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    setting: str = Field(description="Where the product is and what is around it.")
    product: str = Field(
        description="How the product sits in the frame: whole, large, which side to camera, "
        "held or worn if the plan says so."
    )
    light: str = Field(description="Where the light comes from and how it falls on the product.")
    framing: str = Field(description='The framing, such as "close-up, product fills the middle".')
    anything_else: str = Field(description='Anything else the picture needs, or "not needed here".')


def silent_picture_prompt(form: SilentPictureForm, picture_jobs: Sequence[str]) -> str:
    """Jobs are already labelled in the same order as the pictures being sent."""
    boxes = (form.setting, form.product, form.light, form.framing, form.anything_else)
    return " ".join(filter(None, map(_box, (*picture_jobs, *boxes))))


class SilentVideoForm(BaseModel):
    """Describe the product shot's framing, visible movement and quiet on-set sounds.
    Code sends those separately and adds the planned off-camera voice when there is one."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    frame_shows: str = Field(description="The kind of shot, where it is and what it shows.")
    product: str = Field(description="The product in one phrase: colour, material and shape.")
    camera_move: str = Field(
        default="",
        description="Name the camera move in film words (Push In, Pull Out, Arc Shot, Pan, "
        "Tilt, Slider). Say where it starts, how it travels across the whole shot, where it "
        "ends and how the background shifts with it.",
    )
    light: str = Field(
        description="Name what light moves, its direction and the part of the product it crosses. "
        'Write "not needed here" if there is no light movement.'
    )
    background: str = Field(
        default="",
        description="Name a visible movement of the background itself based on the picture, "
        'separate from camera travel, or write "not needed here". At least one of light and '
        "background must name a visible event.",
    )
    action: str = Field(
        default="",
        description="Describe the planned action as ordered, visible events at real speed that "
        'fill the whole clip, or write "not needed here" if there is no action.',
    )
    soundscape: str = Field(
        default="",
        description="The place's own quiet sounds. Code handles speech and the ad's music.",
    )
    lock_line: str = Field(
        description="One closing line: the product keeps its exact shape, colour and details. "
        "In a pinned shot, the product lies still. Otherwise the planned action can "
        "move it."
    )

    def motion_problem(self) -> str:
        if not _box(self.camera_move):
            return "Name the camera move and where it starts and ends."
        if not (_box(self.light) or _box(self.background)):
            return "Name at least one visible movement of the light or the background."
        return ""


NO_SILENT_VOCALS = "no speech, murmurs, or vocal sounds."
SILENT_SHOT_HEADING = "integrated_multimodal_description: [Shot {shot}]"
SILENT_SOUNDSCAPE_HEADING = "overall_soundscape:"
SILENT_MUSIC_LINE = "non_diegetic_music: N/A"


def silent_video_prompt(
    form: SilentVideoForm,
    *,
    shot: int,
    pinned: bool,
    action: str = "",
    line: str = "",
    voice_words: str = "",
) -> str:
    planned = _box(action)
    beats = _box(form.action)
    description = " ".join(
        filter(
            None,
            [
                _box(form.frame_shows),
                _box(form.product),
                _box(form.camera_move),
                _box(form.light),
                _box(form.background),
                planned,
                beats if beats != planned else "",
                _box(form.lock_line)
                or (
                    "The product keeps its exact shape and lies still."
                    if pinned
                    else "The product keeps its exact shape."
                ),
            ],
        )
    )
    quiet = _box(form.soundscape).rstrip(".?!") or "Quiet sound from the setting"
    sound = (
        f"{quiet}. {_off_camera_voice(line, voice_words)}"
        if line
        else f"{quiet}, {NO_SILENT_VOCALS}"
    )
    return (
        f"{SILENT_SHOT_HEADING.format(shot=shot)} {description}\n"
        f"{SILENT_SOUNDSCAPE_HEADING} {sound}\n"
        f"{SILENT_MUSIC_LINE}"
    )
