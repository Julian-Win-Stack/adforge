"""Scene fields shared by plans and scene edits."""

from collections.abc import Collection, Mapping
from typing import Literal

from pydantic import BaseModel, Field, StrictInt, field_validator

TalkingStyle = Literal["selfie", "propped", "talking while doing it"]
ProductState = Literal["in its box", "out of the box", "in use", "beside its box"]
BOX_STATES = ("in its box", "beside its box")


def packaging_photo_number(number: int | None) -> int | None:
    """`number` as a packaging photo: a library number, which starts at 1, or None."""
    if number is not None and number < 1:
        raise ValueError("packaging_photo is a picture's library number, from 1, or null for none.")
    return number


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
