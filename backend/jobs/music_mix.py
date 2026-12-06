"""The music levels chosen for one ad, including overrides on its finished timeline."""

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StrictFloat

type FiniteSecondsOrLevel = Annotated[StrictFloat, Field(allow_inf_nan=False)]


class MusicMoment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start: FiniteSecondsOrLevel = Field(description="Start second on the finished ad's timeline.")
    end: FiniteSecondsOrLevel = Field(description="End second on the finished ad's timeline.")
    level: FiniteSecondsOrLevel = Field(description="Music level from 0 to 1 for this moment.")


class MusicMix(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    under_voice: FiniteSecondsOrLevel = Field(
        default=0.2, description="Music level from 0 to 1 under speech."
    )
    alone: FiniteSecondsOrLevel = Field(
        default=0.9, description="Music level from 0 to 1 without speech."
    )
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
        """Fit an explicit choice to this timeline and describe each correction."""
        notes = []

        def fit_level(name: str, level: float) -> float:
            fitted = min(1.0, max(0.0, level))
            if fitted != level:
                original = str(level).removesuffix(".0")
                notes.append(
                    f"Music level {name} {original} is outside 0 to 1, "
                    f"so code set it to {fitted:g}."
                )
            return fitted

        under_voice = fit_level("under_voice", self.under_voice)
        alone = fit_level("alone", self.alone)
        moments = []
        for number, moment in enumerate(self.moments, 1):
            level = fit_level(f"for moment {number}", moment.level)
            first, last = sorted((moment.start, moment.end))
            start, end = max(0.0, first), min(seconds, last)
            if start >= end:
                notes.append(
                    f"Music moment {number} was dropped because it has no duration "
                    f"within the {seconds:g}-second ad."
                )
                continue
            if (start, end) != (moment.start, moment.end):
                notes.append(
                    f"Music moment {number} plays from second {start:g} to {end:g}, "
                    f"fitted by code into the {seconds:g}-second ad."
                )
            moments.append(MusicMoment(start=start, end=end, level=level))
        return MusicMix(under_voice=under_voice, alone=alone, moments=tuple(moments)), notes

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
