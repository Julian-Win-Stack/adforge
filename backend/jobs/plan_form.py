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
    PrivateAttr,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from . import pace
from .clothes_ad_notes import CLOTHES_AD_DISTANCES, END_PICTURE_WHEN

OWNER_ASKED_FOR_BOX = (
    "The shop owner's own words asking for this shot, quoted exactly. Only when the "
    "owner asked for a shot the photo does not show."
)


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
type EndsOnEndPicture = Literal["yes", "no"]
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

# Spec #1640 part 10.1, word for word. Read also at the end of the plan's product_motion box.
PRODUCT_MOTION_FACT = (
    "The video model redraws a product that turns, swings or is handled in the clip, so it "
    "comes out a different shape from the shop's. A product that stays still while the "
    "camera, the light, the people or the background move keeps its shape, so that shot can "
    "be the shop's real product from start to end."
)

# Spec #1640 part 10.1, word for word. Read in the plan's photo_showing_shot box and in
# draw_scene_picture's description.
REAL_PRODUCT_FACT = (
    "A drawn product is close to the real one and never the same, and shop owners notice; "
    "a shop photo is the real product. Only the product's solid main part is taken from a "
    "photo (a pendant without its chain, a bottle without the hand holding it); the person, "
    "pose, place, light and any chain, cord or strap are drawn new around it. So the photo's "
    "pose, chain length and who wears it do not matter (the product keeps the photo's angle, "
    "light and reflections, so a straight-on photo in plain light suits a shot on a person): "
    "a photo fits a shot whenever the shot sees the product's main part from the same side as "
    "the photo does, whole, with nothing in front of it, and that shot gets the shop's real "
    "product in it, exact, people allowed. Any other view is drawn by the picture model, which "
    "gets small details wrong. So prefer shots the shop's real product can go into, and draw "
    "only when the story needs a view no photo has. "
    f"{PRODUCT_MOTION_FACT} {PHOTO_DETAIL_FACT}"
)

# Opens the plan's place box when the product itself changes the light or the look, so the app
# adds no shared light and every scene names its own (jobs/scene_look.py, spec #2125).
LIGHT_PER_SHOT = "light per shot:"

# Spec #2125, change 12. Read at the end of the plan's start_photo box.
SCREEN_OR_PAPER_FACT = (
    "Some products are used on a screen or on paper and have no body to film: software, an app, "
    "a site, a download, a printable, the inside of a book or a course. The picture model makes "
    "up what is on a screen or a page it draws. So the scene that shows what the buyer gets and "
    "does with it shows the shop's own picture of that screen or page, in one of two ways. "
    "Either the scene starts from the picture as it is: its number here, with the screen or page "
    "still in the clip and only the camera, the light or what is around it moving. Or the "
    "picture is laid over the footage on the words page: this box null, and shows and carries "
    "name its library number and what the viewer reads in it. Either way it fills most of the "
    "frame's width, for long enough to take in; a small screen or page at the back of a scene "
    "does not count as showing it. Choose a picture the list says is shown as it is. One the "
    "on-screen check speaks against is left out of the words page, and the picture model redraws "
    "it when a shot starts from it."
)

type PhotoShowingShot = Annotated[int, Field(ge=1, le=99_999_999)] | Literal["none"]

PHOTO_THIS_WAY_BOX = (
    "For a shot that shows the product: the library number of the ONE real photo this shot is "
    "drawn from, a shop photo or a customer's photo. The picture model draws only what that "
    "photo shows of the product, so pick the photo that shows the product from the side the "
    "shot's camera sees, whatever the person in it is doing, with the product's own shape as "
    "the shot needs it (bent, folded or opened only when the shot shows it so): the one that "
    "shows the most of what the camera will see, with the product largest and sharpest. When no "
    "photo shows that side, turn the camera or change the action to a side a photo shows. With "
    "use_shop_photo's method draw_around the shop photo stays in the frame and only the scene "
    'around it is drawn. "none" only when no photo shows the product at all. Null for a shot '
    "that does not show the product."
)


def photo_showing_shot_text(shown_by: PhotoShowingShot | None) -> str:
    """The box's answer as the scene column keeps it."""
    return "" if shown_by is None else str(shown_by)


def photo_showing_shot_saved(saved: str) -> PhotoShowingShot | None:
    """The scene column's text back in the box's shape: blank when it was never asked."""
    if not saved:
        return None
    return "none" if saved == "none" else int(saved)


class ProductShotChoices(BaseModel):
    product_setting: str = Field(
        default="",
        description="For a product shot, where it happens, what surface the product sits on, "
        "where its light comes from and what is nearer and farther away. A shot that starts "
        "from a plain shop photo (the product alone on a plain background) needs it too: it is "
        "the place and light drawn around the real product. A shot that starts from a shop "
        "photo already showing a real place needs none. When the plan's place box starts with "
        f"'{LIGHT_PER_SHOT}', every drawn scene needs it, with people or without: the place, and "
        "the light and look this scene has before or after the product changes them.",
    )
    distance: ShotDistance | None = Field(
        default=None,
        description="For a product shot, wide shows it in its setting, close fills the frame with "
        "the product, and detail fills the frame with one part. In a clothes ad, every shot says "
        f"it, with or without a person: {CLOTHES_AD_DISTANCES}. {CLOSE_VIEW_FACT}",
    )
    ends_on_end_picture: EndsOnEndPicture | None = Field(
        default=None,
        description="Only in a clothes ad, for every shot: whether the clip is made to land on an "
        "end picture, a picture edited from its starting picture or a closer crop of it. "
        f"{END_PICTURE_WHEN[0].upper()}{END_PICTURE_WHEN[1:]}. Null in every other ad and for a "
        "words-page scene.",
    )
    photo_showing_shot: PhotoShowingShot | None = Field(
        default=None,
        description="A shop photo can be a frame of a page video. "
        "For a product shot with no person and no hand: the library number of the "
        'shop photo that already shows this shot, or "none" when no shop photo shows it. '
        "For a shot with people that shows the product: the library number of the shop photo "
        "whose real product goes into it (made with use_shop_photo and real_product_in_scene), "
        'or "none" with draw_reason. '
        f"{REAL_PRODUCT_FACT} So a product shot a photo shows starts from it (start_photo). A "
        "plain shop photo shown as it is looks like a catalogue page, so for a plain photo code "
        "keeps the real product exactly where the photo has it and draws the place and light of "
        "product_setting around it. The product can only appear in the view the photo has.",
    )
    photo_this_way: PhotoShowingShot | None = Field(default=None, description=PHOTO_THIS_WAY_BOX)
    owner_asked_for: str | None = Field(default=None, description=OWNER_ASKED_FOR_BOX)
    draw_reason: str = Field(
        default="",
        description="For a product shot: only when photo_showing_shot names a photo and "
        "start_photo is null, why this shot is drawn anyway. For a shot with people: when "
        'photo_showing_shot is "none", why it is drawn rather than holding the real product. '
        f"{PHOTO_DETAIL_FACT}",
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
        description="The library number of an original shop photo or a page-video frame "
        f"of this ad's product option, or null to draw. {SCREEN_OR_PAPER_FACT}",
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
    _saved_without_photo_this_way: bool = PrivateAttr(default=False)

    @model_validator(mode="after")
    def _remember_box_missing_at_restart(self, info: ValidationInfo) -> FreeScenePlan:
        context = info.context or {}
        self._saved_without_photo_this_way = bool(
            context.get("restarted")
            and context.get("form_version") == 0
            and "photo_this_way" not in self.model_fields_set
        )
        return self

    def saved_without_photo_this_way(self) -> bool:
        """A restarted call predating the box can still commit its plan."""
        return self._saved_without_photo_this_way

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
            ends_on_end_picture=self.ends_on_end_picture,
            photo_showing_shot=self.photo_showing_shot,
            photo_this_way=self.photo_this_way,
            owner_asked_for=self.owner_asked_for or "",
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
