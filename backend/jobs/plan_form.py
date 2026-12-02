"""The Producer's plan, shared by the tools that write and edit an ad."""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type OnScreen = Literal["talking", "using", "product", "text"]
type StartsFrom = Literal["real_photo", "drawn"]
type Sound = Literal["speaking", "voice_over", "music"]


class ScenePlan(BaseModel):
    """What a scene shows and sounds like, and how long it plays."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    shows: str = Field(description="Who is in the shot, what visibly happens and where.")
    on_screen: OnScreen = Field(
        description='"talking": a person talking. "using": a person using or wearing the '
        'product. "product": a product shot, which can show a hand. "text": only text.'
    )
    sound: Sound = Field(
        description='A person speaking on screen ("speaking"), a "voice_over", or only "music".'
    )
    seconds: float | None = Field(default=None, description="The scene's length in seconds.")
    line: str | None = Field(default=None, description="The spoken words, or null for music only.")
    saved_person_in_shot: bool = Field(
        description="Whether the ad's saved person appears. Always true for a talking scene."
    )
    photo_check: str = Field(
        default="",
        description="The library photo that already shows this exact shot, or 'none shows it'.",
    )
    starts_from: StartsFrom = Field(
        description='A shop photo ("real_photo") or a drawn picture. For only text, use "drawn" '
        "and leave the starting photo empty. The words page draws the scene."
    )
    start_photo: int | None = Field(
        default=None, description="The starting shop photo's library number, or null when drawn."
    )


class SavedPerson(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    looks: str = Field(min_length=1, description="How the ad's saved person looks.")
    gender: Literal["man", "woman"] = Field(description="How the saved person presents.")


class PlanForm(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    scenes: Sequence[ScenePlan] = Field(description="The scenes, in the order they play.")
    person: SavedPerson | None = Field(
        default=None, description="The ad's saved person. Null when no scene uses that person."
    )
    voice: str | None = Field(
        default=None, description="How the voice sounds, or null when no scene has speech."
    )
    music_mood: str = Field(
        description="Full music brief: duration in words, tempo in beats per minute, "
        "two to four instruments, where the music builds and lifts, instrumental only "
        "with no vocals, and what to avoid."
    )
    product_option: str | None = Field(
        default=None, description="The pack, size or other option sold, in the shop's own words."
    )
    product_colour: str | None = Field(default=None, description="The colour the ad shows, if any.")
    product_photos: list[int] = Field(
        description="Library numbers of the product photos for this ad."
    )
