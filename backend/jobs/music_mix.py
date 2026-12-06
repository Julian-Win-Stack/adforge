"""The music levels chosen for one ad, including overrides on its finished timeline."""

from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictFloat


def _music_level(value: float) -> float:
    """A level outside 0 to 1 is clamped to it."""
    return min(1.0, max(0.0, value))


type MusicLevel = Annotated[StrictFloat, AfterValidator(_music_level)]


class MusicMoment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start: StrictFloat = Field(description="Start second on the finished ad's timeline.")
    end: StrictFloat = Field(description="End second on the finished ad's timeline.")
    level: MusicLevel = Field(description="Music level from 0 to 1 for this moment.")


class MusicMix(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    under_voice: MusicLevel = Field(
        default=0.2, description="Music level from 0 to 1 under speech."
    )
    alone: MusicLevel = Field(default=0.9, description="Music level from 0 to 1 without speech.")
    moments: tuple[MusicMoment, ...] = Field(
        default=(),
        description="Overrides on the finished timeline. Later entries win where they overlap.",
    )

    @classmethod
    def saved(cls, record: dict[str, Any] | None) -> MusicMix:
        return cls.model_validate(record) if record is not None else DEFAULT_MUSIC_MIX

    def record(self) -> dict[str, Any] | None:
        return self.model_dump(mode="json") if self != DEFAULT_MUSIC_MIX else None

    def fitted(self, seconds: float) -> tuple[MusicMix, list[str]]:
        """The mix with each moment put in order and clamped into the ad, and a line for each
        moment code changed."""
        moments, notes = [], []
        for number, moment in enumerate(self.moments, 1):
            start, end = sorted(min(seconds, max(0.0, edge)) for edge in (moment.start, moment.end))
            if (start, end) != (moment.start, moment.end):
                notes.append(
                    f"Music moment {number} plays from second {start:g} to {end:g}, fitted by "
                    f"code into the {seconds:g}-second ad."
                )
            moments.append(moment.model_copy(update={"start": start, "end": end}))
        return self.model_copy(update={"moments": tuple(moments)}), notes

    def through(self, seconds: float) -> MusicMix:
        """A later cut can be shorter. Keep the saved times for the next edit, but report and
        play only the part that still fits this cut."""
        moments = tuple(
            moment.model_copy(update={"end": min(moment.end, seconds)})
            for moment in self.moments
            if moment.start < min(moment.end, seconds)
        )
        return self.model_copy(update={"moments": moments})


DEFAULT_MUSIC_MIX = MusicMix()
