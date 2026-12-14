"""The Producer's plan, shared by the tools that write and edit an ad."""

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from enum import IntFlag
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from . import pace


def speech_budget() -> str:
    """Describe the speech limits using the same pace as the plan checks."""
    words_per_second = pace.FIXED_WORDS_PER_SECOND
    shortest = pace.SHORTEST_SPOKEN_CLIP_SECONDS
    longest_line = pace.LONGEST_BROLL_LINE_SECONDS
    return (
        f"Speech is planned at {words_per_second:g} words a second. A filmed clip runs the "
        f"line plus {pace.SECONDS_AFTER_THE_LINE:g} s, at least {shortest:g} s and "
        f"at most {pace.LONGEST_CLIP_SECONDS:g} s, so a line takes under "
        f"{longest_line:g} s to say (about {int(longest_line * words_per_second)} words). "
        "Saying the line must take no longer than the scene's planned seconds: about "
        f"{int(shortest * words_per_second)} words in a {shortest:g}-second scene."
    )


type OnScreen = Literal["talking", "using", "product", "text"]
type StartsFrom = Literal["real_photo", "drawn"]
type Sound = Literal["speaking", "voice_over", "music"]
type ShotDistance = Literal["wide", "close", "detail"]
type ProductMotion = Literal["not shown", "still", "moved"]


class ShotPermission(IntFlag):
    SETTING = 1
    REPEAT_VIEW = 2
    STILL_MOTION = 4


def owner_shot_quote_help(shows: str) -> str:
    """What an owner_shot_quote box is for, with `shows` naming the box for what a shot shows."""
    return (
        "Fill this only when the shop owner's own sentence asks for one of three things for "
        "this shot: a plain shop photo or plain background as its setting, the same view as "
        "another shot, or a still shot with no movement. Quote that sentence exactly. For "
        f"anything else the owner asked of this shot, leave this empty and put it in {shows}."
    )


_restoring_archived_plan: ContextVar[bool] = ContextVar("restoring_archived_plan", default=False)


def restoring_archived_plan() -> bool:
    return _restoring_archived_plan.get()


@contextmanager
def restore_archived_plan() -> Iterator[None]:
    """Let the owner-notes replay use the choices captured in a saved ad."""
    token = _restoring_archived_plan.set(True)
    try:
        yield
    finally:
        _restoring_archived_plan.reset(token)


AdLook = Annotated[str, StringConstraints(strip_whitespace=False)]
MUSIC_FROM_FEELING = (
    "Write a short timed script. Start with what the ad is for and its one feeling. "
    "Choose the tempo from how fast the shots change and name instruments that belong "
    "in the product's world. Start the music at once, with no quiet intro. Say what changes "
    "at which second as the scenes play, with the lift on the key moment. Say how it ends "
    "at the ad's length. Instrumental only."
)
# A blank one is filled by the tool that reads it, which says so in its answer.
PlanWords = Annotated[str, StringConstraints(strip_whitespace=False)]
PURPOSE_DESCRIPTION = "The one thing this scene must show for the ad's idea to work."
FILMED_CUT_LIMIT = (
    f"More than 0, and at most {pace.LONGEST_CLIP_SECONDS} for a filmed scene, "
    "the video model's longest clip. A text-only scene needs at least one frame."
)
AD_TARGET_LIMIT = (
    f"The ad's target can be at most {pace.MAX_AD_TARGET_SECONDS:,} seconds, "
    "including the end card."
)
CastName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
EARLIER_PRESENTER = "presenter"
CAST_AGE_DESCRIPTION = (
    "Give the age in words as part of a decade. Use the age suggested by the shop's photos, "
    "or by the buyer this product and idea speak to. An unspecified age comes back random "
    "from the picture model. When only the owner knows the buyers, use an Ideas card question "
    "with your pick marked."
)
_CAST_AGE = re.compile(
    r"(?:early|mid|late)[ -]"
    r"(?:teens|twenties|thirties|forties|fifties|sixties|seventies|eighties|nineties)",
    re.IGNORECASE,
)


def is_cast_age(age: str) -> bool:
    return _CAST_AGE.fullmatch(age.strip()) is not None


class ScenePlan(BaseModel):
    """What a scene shows and sounds like, and how long it plays."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    shows: str = Field(description="Who or what is in the shot, what visibly happens and where.")
    on_screen: OnScreen = Field(
        description='"talking": a person talking. "using": a person using or wearing the '
        'product. "product": focus on the product, and a hand can enter or hold it. '
        '"text": only text.'
    )
    sound: Sound = Field(
        description='A person speaking on screen ("speaking"), a "voice_over", or only "music".'
    )
    seconds: float | None = Field(default=None, description="The scene's length in seconds.")
    line: str | None = Field(
        default=None, description="The spoken words, or null for music only. " + speech_budget()
    )
    saved_person_in_shot: bool = Field(
        description="Whether the ad's saved person appears. Always true for a talking scene."
    )
    photo_check: str | None = Field(
        default=None,
        exclude=True,
        description="One line on the library photo that already shows this exact shot, or 'none "
        "shows it'. Null for a text-only scene.",
    )
    starts_from: StartsFrom = Field(
        description='A shop photo ("real_photo") or a drawn picture. For only text, use "drawn" '
        "and leave the starting photo empty. The words page draws the scene."
    )
    start_photo: int | None = Field(
        default=None, description="The starting shop photo's library number, or null when drawn."
    )
    product_motion: ProductMotion | None = None


CLOSE_VIEW_FACT = (
    "The picture model tends to redraw small fine detail wrong "
    "(thin chains, small charms, fine print come out heavier or changed) when asked for a "
    "new close view. So a close view is best a crop of the shop photo's real pixels, used "
    "as the end of a pinned push-in (show_close_frame): wide plus close is one shot, not two."
)


# Spec #1640 part 10.1, word for word. Read at the end of use_shop_photo's IN_SCENE_FACT, the
# plan's draw_reason box and every drawn_because box.
PHOTO_DETAIL_FACT = (
    "Whether a shop photo is sharp enough for the size the product is laid at is measured by "
    "use_shop_photo when it is called, not by eye: a refusal costs nothing and gives the "
    "numbers and the widest size that keeps the line. A small product laid small in the frame "
    "needs few pixels, so how small the product looks in the photo does not tell."
)

# Spec #1688 part 5.3, word for word. Read also at the end of the plan's product_motion box.
PRODUCT_MOTION_FACT = (
    "Measured with the video model: a still product whose clip's last frame was pinned to a "
    "picture made from the shop's real product held in 14 of 16 clips; an unpinned clip of a "
    "small pendant kept it in 0 of 2; a card swung by a hand lost its letters mid-clip even "
    "with an end picture. A clip where a hand moves a big real product is not measured yet."
)

# Spec #1688 part 5.3, word for word: shots are planned around the views the shop photos show.
# Read at the end of REAL_PRODUCT_FACT.
SHOTS_FROM_PHOTOS = (
    "How product shots are made here: the shop's real product can appear only the way a listed "
    "shop photo shows it (that side, that state), and in that view it can be moved, sized, "
    "tilted, held, handed over, have things lie on it or stand beside it; any other look is "
    "drawn by the picture model, which gets the product's details wrong. So write each shot "
    "that shows the product around one of those photo views. An action that would change how "
    "the product itself looks (opening or closing it, taking a piece out, cutting it, turning "
    "it to a side no photo shows) is written so the product still looks as photographed: the "
    "extra thing is drawn beside it (the full real box with a drawn slice in a hand, the real "
    "bag with a drawn piece), or the change happens out of frame or between shots. When the "
    "shop owner asks for something no photo shows, first find the shot that gives them what "
    "they asked for with the product as photographed, and say in one line what you did; when "
    "no such shot exists, their words win and that shot is drawn. The shop's product is also "
    "what is inside its package and how it looks served, when a shop photo shows that (the "
    "food itself, the food on a plate): such a photo's real product is pasted as it is, the "
    "same way, so a shot of the food without its package names that photo."
)

# Spec #1688 part 5.3, word for word. Read in the plan's photo_showing_shot box and in
# draw_scene_picture's description.
REAL_PRODUCT_FACT = (
    "A drawn product is close to the real one and never the same, and shop owners notice; "
    "a shop photo is the real product. Only the product's solid main part is taken from a "
    "photo (a pendant without its chain, a bottle without the hand holding it); the person, "
    "the hands, the pose, the place, the light and any chain, cord or strap are drawn new "
    "around it. So the photo's pose, chain length and who wears or holds it do not matter "
    "(the product keeps the photo's angle, light and reflections, so a straight-on photo in "
    "plain light suits a shot on a person): a photo's real product fits any shot that sees the "
    "product's main part from the same side as the photo does, people and hands included: "
    "resting, worn, held, handed over or in use, a hand gripping it at its edges, laid at any "
    "size and place in the frame, turned in the picture's plane, or bigger than the frame so "
    "only part of a big product shows. No shop photo needs to show the shot itself: code "
    "cuts the product out and the picture model draws the rest. Any other side of the product "
    "is drawn by the picture model, which gets small details wrong. "
    f"{PRODUCT_MOTION_FACT} {PHOTO_DETAIL_FACT} "
    "Things may lie on a pasted product or be held in front of it (wool on a carder's "
    "pins, food on a board, a hand): code pastes the real product only where it is still "
    "seen and keeps them as drawn, so something covering part of it is no reason to draw it. "
    f"{SHOTS_FROM_PHOTOS}"
)

type PhotoShowingShot = Annotated[int, Field(ge=1, le=99_999_999)] | Literal["none"]


def photo_showing_shot_text(shown_by: PhotoShowingShot | None) -> str:
    """The box's answer as the scene column keeps it."""
    return "" if shown_by is None else str(shown_by)


def photo_showing_shot_saved(saved: str) -> PhotoShowingShot | None:
    """The scene column's text back in the box's shape: blank when it was never asked."""
    if not saved:
        return None
    return "none" if saved == "none" else int(saved)


def _photo_box_required(schema: dict[str, Any]) -> None:
    """The which-photo box is required in the form the model reads ("none" is one of its
    choices), so a plan is never sent back for it (spec #1688 part 5.1). The Python default
    stays None so a plan saved before it still loads."""
    required = schema.setdefault("required", [])
    if "photo_showing_shot" in schema.get("properties", {}) and (
        "photo_showing_shot" not in required
    ):
        required.append("photo_showing_shot")


class ProductShotChoices(BaseModel):
    model_config = ConfigDict(json_schema_extra=_photo_box_required)

    product_setting: str = Field(
        default="",
        description="For a product shot, where it happens, what surface the product sits on, "
        "where its light comes from and what is nearer and farther away. A shot that starts "
        "from a plain shop photo (the product alone on a plain background) needs it too: it is "
        "the place and light drawn around the real product. A shot that starts from a shop "
        "photo already showing a real place needs none.",
    )
    distance: ShotDistance | None = Field(
        default=None,
        description="For a product shot, wide shows it in its setting, close fills the frame with "
        "the product, and detail fills the frame with one part. " + CLOSE_VIEW_FACT,
    )
    photo_showing_shot: PhotoShowingShot | None = Field(
        default=None,
        description="For every shot that shows the product, people and hands or not: the "
        "library number of the shop photo whose real product goes into it (made with "
        "use_shop_photo and real_product_in_scene; a plain photo in a shot with no people may "
        'start it as start_photo), or "none" with draw_reason. '
        f"{REAL_PRODUCT_FACT} A plain shop photo shown as it is looks like a catalogue page, so "
        "code keeps the real product and draws the place and light of product_setting around "
        "it.",
    )
    draw_reason: str = Field(
        default="",
        description='When photo_showing_shot is "none": why this shot is drawn rather than '
        "holding the shop's real product. For a product shot with no people: also when "
        "photo_showing_shot names a photo and start_photo is null, why this shot is drawn "
        f"anyway. {PHOTO_DETAIL_FACT}",
    )

    @model_validator(mode="before")
    @classmethod
    def _without_retired_boxes(cls, value: Any) -> Any:
        if isinstance(value, dict) and "plain_photo_reason" in value:
            # Calls saved before real photo first carry the retired box.
            value = {name: box for name, box in value.items() if name != "plain_photo_reason"}
        return value


class SceneWithPurpose(ScenePlan, ProductShotChoices):
    purpose: PlanWords | None = Field(
        default=None, description=PURPOSE_DESCRIPTION + " Null keeps the saved purpose."
    )
    people: list[str] | None = None
    speaker: str = ""
    # Saved on scenes planned while an owner quote could allow a plain, repeated or still shot.
    owner_shot_quote: str = ""
    owner_shot_permissions: int = 0
    owner_video: int | None = None


OWNER_VIDEO_HELP = (
    "For a shot that plays a stretch of a video the owner sent in this chat as it was filmed, "
    'when the owner asked for it: that video\'s number ("owner video 2" is 2). Nothing is '
    "drawn or filmed for it. Null for every other shot."
)


class FreeScenePlan(ProductShotChoices):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    purpose: PlanWords | None = Field(
        default=None, description=PURPOSE_DESCRIPTION + " Null keeps the saved purpose."
    )
    shows: str = Field(description="Who is there, what happens and where, in your own words.")
    people: list[CastName] = Field(
        default_factory=list, description="Names of the cast members visible in this scene."
    )
    speaker: CastName | None = Field(
        default=None,
        description="The one cast member who says the line. Outside people means off camera. "
        "Required when the scene shows people and has a line.",
    )
    line: str | None = Field(
        default=None,
        description="The words to say, or null for no speech. " + speech_budget(),
    )
    seconds: float = Field(
        description=f"The planned cut in seconds before the edit. {FILMED_CUT_LIMIT} "
        f"{AD_TARGET_LIMIT}"
    )
    start_photo: int | None = Field(
        default=None,
        description="The library number of an original shop photo of this ad's product option, "
        "or null to draw.",
    )
    text_only: bool = Field(
        description="True only for a words-page scene the owner asked to have no clip."
    )
    owner_video: int | None = Field(default=None, ge=1, description=OWNER_VIDEO_HELP)
    product_motion: ProductMotion | None = Field(
        default=None,
        description='For a filmed scene. "not shown" when the product is absent. '
        '"still" when the product stays still even if the camera or hands next to it move. '
        '"moved" when the product is carried, turned, opened or otherwise moves, including '
        "when worn on a body that moves. Null for a words-page scene with no clip. "
        + PRODUCT_MOTION_FACT,
    )

    @field_validator("purpose")
    @classmethod
    def _blank_purpose(cls, value: str | None) -> str | None:
        return value if value and value.strip() else None

    @model_validator(mode="before")
    @classmethod
    def _from_earlier_scene(cls, value: Any) -> Any:
        if not isinstance(value, dict) or "saved_person_in_shot" not in value:
            return value
        value = value.copy()
        if value.pop("saved_person_in_shot"):
            value.setdefault("people", [EARLIER_PRESENTER])
            if value.get("line"):
                value.setdefault("speaker", EARLIER_PRESENTER)
        return value

    def for_storage(
        self, *, owner_shot_permissions: int = 0, owner_shot_quote: str = ""
    ) -> SceneWithPurpose:
        """Give the existing card, clip and caption code the choices it reads."""
        starts: StartsFrom = "real_photo" if self.start_photo is not None else "drawn"
        if self.text_only:
            on_screen: OnScreen = "text"
            sound: Sound = "music"
        elif self.line and self.speaker in self.people:
            on_screen, sound = "talking", "speaking"
        else:
            on_screen = "using" if self.people else "product"
            sound = "voice_over" if self.line else "music"
        return SceneWithPurpose(
            purpose=self.purpose,
            shows=self.shows,
            saved_person_in_shot=bool(self.people),
            people=list(dict.fromkeys(self.people)),
            speaker=self.speaker or "",
            line=self.line,
            seconds=self.seconds,
            start_photo=self.start_photo,
            on_screen=on_screen,
            starts_from=starts,
            sound=sound,
            product_setting=self.product_setting,
            distance=self.distance,
            photo_showing_shot=self.photo_showing_shot,
            draw_reason=self.draw_reason,
            owner_shot_quote=owner_shot_quote,
            owner_shot_permissions=owner_shot_permissions,
            owner_video=None if self.text_only else self.owner_video,
            product_motion=None if self.text_only else self.product_motion,
        )


class NewFreeScenePlan(FreeScenePlan):
    purpose: PlanWords | None = Field(default=None, description=PURPOSE_DESCRIPTION)


class SavedPerson(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    looks: str = Field(min_length=1, description="How the ad's saved person looks.")
    gender: Literal["man", "woman"] = Field(description="How the saved person presents.")


class CastMember(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    name: CastName = Field(
        description="A short name used when this person appears or speaks. Each person gets a "
        "different name."
    )
    looks: str = Field(
        description="Describe hair, grooming, clothes and small accessories that fit the brand. "
        "Cast a good-looking, well-styled person the buyer might know, or an ordinary-looking "
        "person when the idea needs one or the product sells a result the viewer needs to trust. "
        "Get the look from styling, grooming, posture and natural light. Leave out body "
        "descriptions and praise of the face, which distort proportions and make faces glossy."
    )
    gender: Literal["man", "woman"] = Field(description="How the person presents.")
    voice: str = Field(description="How the voice sounds, or empty for a person who never speaks.")
    age: str = Field(default="", description=CAST_AGE_DESCRIPTION)
    wears_product: bool = Field(
        default=False,
        description="True when this person wears or carries the product on their body.",
    )
    worn_photo: int | None = Field(
        default=None,
        description="An original shop photo's library number showing someone wearing this ad's "
        "product option, or null if there is none. A real photo gives the model a more reliable "
        "reference for build, fit and how the product hangs than a description.",
    )

    def identity(self) -> str:
        age = f" in their {self.age}" if self.age else ""
        return f"a {self.gender}{age}"


class PlannedCastMember(CastMember):
    age: str = Field(description=CAST_AGE_DESCRIPTION)

    @model_validator(mode="before")
    @classmethod
    def _age_for_plan_checks(cls, value: Any) -> Any:
        # The plan check can name the person and recognise an earlier saved cast member.
        if isinstance(value, dict) and value.get("age") is None:
            return value | {"age": ""}
        return value


class _SinglePresenter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    person: SavedPerson | None = Field(
        default=None, description="The ad's saved person. Null when no scene uses that person."
    )
    voice: str | None = Field(
        default=None, description="How the voice sounds, or null when no scene has speech."
    )


class AdPlanChoices(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    look: AdLook | None = Field(
        default=None,
        description="One sentence for this ad's light, colour and camera feel. Saved verbatim.",
    )
    music_mood: str = Field(description="How the ad's music should sound.")
    product_option: str | None = Field(
        default=None,
        description="The pack, size or other option sold, in the shop's own words. When the owner "
        "chose an option on the card, use it or leave this empty.",
    )
    product_colour: str | None = Field(default=None, description="The colour the ad shows, if any.")
    product_photos: list[int] = Field(
        description="Library numbers of the product photos for this ad."
    )


class _PlannedScenes(BaseModel):
    scenes: Sequence[ScenePlan] = Field(description="The scenes, in the order they play.")


class PlanForm(AdPlanChoices, _SinglePresenter, _PlannedScenes):
    """The checked form used by existing plans and by the saved scene representation."""
