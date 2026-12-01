"""Scene fields shared by plans and scene edits."""

from collections.abc import Collection, Mapping
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, StrictInt, field_validator, model_validator

TalkingStyle = Literal["selfie", "propped", "talking while doing it"]
ProductState = Literal["in its box", "out of the box", "in use", "beside its box"]
BOX_STATES = ("in its box", "beside its box")


def packaging_photo_number(number: int | None) -> int | None:
    """`number` as a packaging photo: a library number, which starts at 1, or None."""
    if number is not None and number < 1:
        raise ValueError("packaging_photo is a picture's library number, from 1, or null for none.")
    return number


MOST_OVERLAY_CHARACTERS = 30


def overlay_of_a_few_words(overlay: str | None) -> str | None:
    """`overlay` as given, once it fits in one band along the top: longer text would wrap
    down over the face."""
    if overlay is not None and len(" ".join(overlay.split())) > MOST_OVERLAY_CHARACTERS:
        raise ValueError(
            f"An overlay is a few words: {MOST_OVERLAY_CHARACTERS} characters at most."
        )
    return overlay


BrollKind = Literal["does a job", "shows the problem", "showcase"]


PersonShown = Literal["no face", "has face"]


class Need(BaseModel):
    what: str = Field(description='What the scene needs, in a few words, such as "the gel".')
    photos: list[StrictInt] = Field(
        min_length=1, description="The library numbers of the pictures that show it."
    )

    @field_validator("what")
    @classmethod
    def _not_empty(cls, what: str) -> str:
        if not what.strip():
            raise ValueError("This can't be empty.")
        return what


class ScriptScene(BaseModel):
    """A stored scene's line, action and B-roll details for review or editing."""

    kind: Literal["talking", "broll"] | None = Field(
        default=None,
        description="Whether the person talks on camera or speaks off camera over hands "
        "and product.",
    )
    kind_why: str = Field(
        default="",
        description="For B-roll, what cannot be shown with the product in her hands or on "
        "herself at arm's length.",
    )
    line: str = Field(description="Exactly what the person says in this scene.")
    shows: str | None = Field(
        default=None,
        description="For a B-roll scene, what it shows while the person's voice says the "
        "line, in plain words. Null for a scene where the person talks to camera.",
    )
    broll_kind: BrollKind | None = Field(
        default=None,
        description='For a B-roll scene, "does a job" when the product does something you can '
        'see, "shows the problem" for the problem it fixes before it is used, or "showcase" '
        "when using or wearing it the way the line claims is the proof, such as a bag carried "
        "as a clutch, or a still shot of it when the line is about exactly where it fits or how "
        "it looks. Null for a scene where the person talks to camera.",
    )
    person_shown: PersonShown | None = Field(
        default=None,
        description='For a B-roll scene, "has face" when the presenter\'s face is in it, or '
        '"no face" when it shows no face (any other part of her body is fine). Null for a '
        "scene where the person talks to camera.",
    )
    usage: str | None = Field(
        default=None,
        description="For a B-roll scene, how the product is held and moved: from the page "
        "or the owner's words, or ordinary physical use when neither describes it. Never "
        "invent a feature or result. Null when it is not used or the person talks to camera.",
    )
    result: str | None = Field(
        default=None,
        description='For a "does a job" scene, the result you can see, which the scene ends '
        "on. Null for the other kinds and for a scene where the person talks to camera.",
    )
    thin_film: bool = Field(
        default=False,
        description="True when the problem this scene shows, or the result it ends on, is a "
        "thin film, haze, cloudiness or water spots on a surface.",
    )
    needs: list[Need] = Field(
        default_factory=list,
        description="For a B-roll scene, only how a thing looks that the main photo can't "
        "show, never an action or a pose, each with the numbers of the photos that show it. "
        "Empty when the main photo is enough, and for a scene where the person talks to "
        "camera.",
    )
    # Spec #401's fields, kept with the scene; the whole-plan rules over them are in
    # jobs.plan_rules.
    talking_style: TalkingStyle | None = Field(
        default=None,
        description="For a talking scene, how the presenter is filmed; its camera setup is "
        "never the same as the previous talking scene's. Null for B-roll.",
    )
    product_state: ProductState | None = Field(
        default=None,
        description='For a talking scene, where the product is: "out of the box" is the '
        "product alone, no box shown; never the same as the previous talking scene's. Null "
        "for B-roll.",
    )
    shows_to_lens: bool = Field(
        default=False,
        description="True when the scene's action only shows the product to the lens.",
    )
    packaging_photo: StrictInt | None = Field(
        default=None,
        description='For "in its box" or "beside its box", the library number of the photo '
        "that shows the packaging. Null otherwise.",
    )

    # A validator rather than min_length, which OpenAI's structured output doesn't accept.
    @field_validator("line")
    @classmethod
    def _says_something(cls, line: str) -> str:
        if not line.strip():
            raise ValueError("A scene's line can't be empty.")
        return line

    @field_validator("packaging_photo")
    @classmethod
    def _a_library_number(cls, number: int | None) -> int | None:
        return packaging_photo_number(number)

    @field_validator("shows")
    @classmethod
    def _blank_is_talking(cls, shows: str | None) -> str | None:
        return " ".join(shows.split()) or None if shows is not None else None

    @field_validator("usage", "result")
    @classmethod
    def _blank_is_none(cls, text: str | None) -> str | None:
        return text if text is not None and text.strip() else None

    @model_validator(mode="after")
    def _labelled_as_its_kind(self) -> Self:
        return self.check_broll_details()

    def check_broll_details(self) -> Self:
        """The scene, if its B-roll details are given as its kind needs them."""
        if self.kind == "talking":
            if self.shows is None:
                raise ValueError(
                    "A talking scene needs an action with the product, not a plain talking head."
                )
            return self
        if self.shows is None:
            if self.has_broll_details():
                raise ValueError(
                    "A scene where the person talks to camera has no B-roll kind, person, "
                    "usage, result or needs."
                )
            return self
        if self.broll_kind is None:
            raise ValueError(
                'A B-roll scene needs its kind: "does a job", "shows the problem" or "showcase".'
            )
        if self.person_shown is None:
            raise ValueError('A B-roll scene needs who is in it: "no face" or "has face".')
        if self.broll_kind == "does a job":
            if self.usage is None:
                raise ValueError(
                    'A "does a job" scene needs its usage: how the product is used in it.'
                )
            if self.result is None:
                raise ValueError(
                    'A "does a job" scene needs its result: what you can see at its end.'
                )
        elif self.result is not None:
            raise ValueError(f'A "{self.broll_kind}" scene has no result.')
        # A camera barely sees a thin film: without a photo of it the video guesses, and
        # before looked the same as after (test ads, 08 Oct, N3).
        if self.thin_film and not self.needs:
            raise ValueError(
                "A scene about a thin film needs a photo that shows it among its needs. "
                "Without one, make no scene about it: the voice says it over another B-roll."
            )
        return self

    def has_broll_details(self) -> bool:
        """Whether any of the B-roll details is given."""
        return any(
            (
                self.broll_kind,
                self.person_shown,
                self.usage,
                self.result,
                self.needs,
                self.thin_film,
            )
        )

    def is_broll(self) -> bool:
        """Whether the scene is B-roll: said so, or, with no kind given, it shows something."""
        return self.kind == "broll" or self.kind is None and self.shows is not None

    def quality_fields(self) -> dict[str, Any]:
        """Spec #401's fields as a Scene stores them: a B-roll scene has no talking style,
        product state or packaging photo."""
        broll = self.is_broll()
        return {
            "talking_style": "" if broll else self.talking_style or "",
            "product_state": "" if broll else self.product_state or "",
            "shows_to_lens": self.shows_to_lens,
            "packaging_photo": None if broll else self.packaging_photo,
        }

    def broll_details(self) -> dict[str, Any]:
        """The B-roll details as a Scene stores them: blank for a talking scene."""
        return {
            "broll_kind": self.broll_kind or "",
            "person_shown": self.person_shown or "",
            "usage": self.usage or "",
            "result": self.result or "",
            "needs": [need.model_dump() for need in self.needs],
        }


def needs_missing(scene: ScriptScene, library: Collection[int]) -> str | None:
    """Why a scene's needs name a picture the library doesn't hold, or None."""
    return pictures_missing([number for need in scene.needs for number in need.photos], library)


def pictures_missing(numbers: list[int], library: Collection[int]) -> str | None:
    """Why `numbers` name a picture the library `library` doesn't hold, or None."""
    for number in numbers:
        if number not in library:
            return f"There's no picture {number} in the library."
    return None


Part = Literal[
    "hook",
    "problem",
    "agitate",
    "solve",
    "hero feature",
    "supporting feature",
    "proof",
    "before state",
    "transformation moment",
    "after state",
    "routine",
    "key moment",
    "result",
    "call to action",
]


OwnerPartSource = Literal["owner's words", "invented"]


class OwnerPart(BaseModel):
    """Something of the product no photo shows, drawn from the shop owner's words or invented
    by the planner. Its drawn picture is checked and used without an approval wait."""

    what: str = Field(description="What it is, in a few words.")
    source: OwnerPartSource = Field(
        description='"owner\'s words" when the shop owner described how it looks, "invented" '
        "when you invented its ordinary looks."
    )
    looks: str = Field(
        description="How it looks, in one sentence: the shop owner's, their sentence as they "
        "said it, or yours describing its ordinary looks."
    )

    @field_validator("what", "looks")
    @classmethod
    def _not_empty(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("This can't be empty.")
        return text


class ScenePiece(BaseModel):
    """The video moment a B-roll scene's action is cut from, by number: never by seconds."""

    video: StrictInt = Field(description="The video's number.")
    moment: StrictInt = Field(description="The moment's number in that video.")


PersonGender = Literal["man", "woman"]


def piece_missing(number: int, piece: ScenePiece | None, moments: Mapping[int, int]) -> str | None:
    """Why scene `number`'s `piece` names a moment no watched video has, or None."""
    if piece is None:
        return None
    video, moment = piece.video, piece.moment
    if not moments.get(video):
        return f"Scene {number} names a moment of video {video}: that video has no moments."
    if not 1 <= moment <= moments[video]:
        return (
            f"Scene {number} names moment {moment} of video {video}: that video has moments "
            f"1 to {moments[video]}."
        )
    return None
