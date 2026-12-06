"""The Producer's plan, shared by the tools that write and edit an ad."""

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from enum import IntFlag
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from . import pace

# How much speech fits, built from jobs/pace.py so the box and the checks agree.
_PACE_FACTS = (
    f"Speech is planned at {pace.FIXED_WORDS_PER_SECOND:g} words a second. A filmed clip runs the "
    f"line plus {pace.SECONDS_AFTER_THE_LINE:g} s, at least {pace.SHORTEST_CLIP_SECONDS:g} s and "
    f"at most {pace.LONGEST_CLIP_SECONDS:g} s, so a line takes under "
    f"{pace.LONGEST_BROLL_LINE_SECONDS:g} s to say (about "
    f"{int(pace.LONGEST_BROLL_LINE_SECONDS * pace.FIXED_WORDS_PER_SECOND)} words). Saying the "
    f"line must take no longer than the scene's planned seconds: about "
    f"{int(pace.SHORTEST_CLIP_SECONDS * pace.FIXED_WORDS_PER_SECOND)} words in a "
    f"{pace.SHORTEST_CLIP_SECONDS:g}-second scene."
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
        default=None, description="The spoken words, or null for music only. " + _PACE_FACTS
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


# A model fact told where a close view is planned and after failed pictures (prototype 49).
CLOSE_VIEW_FACT = (
    "The picture model tends to redraw small fine detail wrong (thin chains, small charms, fine "
    "print come out heavier or changed) when asked for a new close view. So a close view is "
    "best a crop of the shop photo's real pixels, used as the end of a pinned push-in "
    "(show_close_frame): wide plus close is one shot, not two."
)


class ProductShotChoices(BaseModel):
    product_setting: str = Field(
        default="",
        description="For a product shot, where it happens, what surface the product sits on, "
        "where its light comes from and what is nearer and farther away.",
    )
    distance: ShotDistance | None = Field(
        default=None,
        description="For a product shot, wide shows it in its setting, close fills the frame with "
        "the product, and detail fills the frame with one part. " + CLOSE_VIEW_FACT,
    )
    plain_photo_reason: str = Field(
        default="",
        description="Why the shot needs a plain shop photo: the studio look is the idea, "
        "the original pixels preserve fine detail or lettering, or buyers must see it as shipped.",
    )


class SceneWithPurpose(ScenePlan, ProductShotChoices):
    purpose: PlanWords | None = Field(
        default=None, description=PURPOSE_DESCRIPTION + " Null keeps the saved purpose."
    )
    people: list[str] | None = None
    speaker: str = ""
    # Saved on scenes planned while an owner quote could allow a plain, repeated or still shot.
    owner_shot_quote: str = ""
    owner_shot_permissions: int = 0


class FreeScenePlan(ProductShotChoices):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    _reads_archived_motion: ClassVar[bool] = False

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
        description="The words to say, or null for no speech. " + _PACE_FACTS,
    )
    seconds: float = Field(
        description="The planned cut in seconds before the edit. More than 0, and at most 15 for "
        "a filmed scene, the video model's longest clip."
    )
    start_photo: int | None = Field(
        default=None, description="The library number of an original shop photo, or null to draw."
    )
    text_only: bool = Field(
        description="True only for a words-page scene the owner asked to have no clip."
    )
    product_motion: ProductMotion | None = Field(
        default=None,
        description='For a filmed scene. "not shown" when the product is absent. '
        '"still" when the product stays still even if the camera or hands next to it move. '
        '"moved" when the product is carried, turned, opened or otherwise moves, including '
        "when worn on a body that moves. Null for a words-page scene with no clip.",
    )

    @model_validator(mode="before")
    @classmethod
    def _from_earlier_scene(cls, value: Any) -> Any:
        if isinstance(value, dict) and cls._fills_purpose(value):
            # A purpose is read downstream; a missing one takes the scene's own words.
            value = value | {"purpose": value["shows"]}
        if not isinstance(value, dict) or "saved_person_in_shot" not in value:
            return value
        value = value.copy()
        if value.pop("saved_person_in_shot"):
            value.setdefault("people", [EARLIER_PRESENTER])
            if value.get("line"):
                value.setdefault("speaker", EARLIER_PRESENTER)
        return value

    @classmethod
    def _fills_purpose(cls, value: dict[str, Any]) -> bool:
        """Whether a scene sent without a purpose takes its `shows` words as one."""
        purpose = value.get("purpose")
        shows = value.get("shows")
        return (
            (purpose is None or (isinstance(purpose, str) and not purpose.strip()))
            and isinstance(shows, str)
            and bool(shows.strip())
        )

    def _keeps_earlier_choices(self) -> bool:
        """Whether empty boxes take a kept earlier scene's saved choices."""
        return False

    def for_storage(self, *, owner_shot_permissions: int = 0) -> SceneWithPurpose:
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
            plain_photo_reason=self.plain_photo_reason,
            owner_shot_permissions=owner_shot_permissions,
            product_motion=None if self.text_only else self.product_motion,
        )


class NewFreeScenePlan(FreeScenePlan):
    purpose: PlanWords = Field(description=PURPOSE_DESCRIPTION)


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
