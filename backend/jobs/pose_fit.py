"""Prototype fix 9, item 4 (Julian's "ok", Dec 18 2026 ~9:4x PM PT): before a shop photo's real
product is pasted into a new place, one vision call asks whether the product, exactly as it is
posed in that photo, can be in the planned picture without being turned or reshaped. Tested by
hand 21 of 21 (fix-9 test T2, part B). An unanswered question never refuses: the paste goes on
as before, with a notice."""

from dataclasses import dataclass

from pydantic import BaseModel, Field

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter, Handoff, Image, UnusableReply

from . import notices
from .models import Job

PURPOSE = "pose_fit"
# The tested words, word for word, with {shot} filled.
QUESTION = (
    "This is a shop photo of a product. It will be cut out and placed into a new picture pixel "
    "for pixel: same tilt, same shape, nothing bent, turned or opened. The new picture: {shot}\n"
    'Can the product be in that picture exactly as it is in this photo? Answer "fits" true or '
    "false and one line why. It does not fit when the photo shows it floating or leaning with "
    "nothing holding it and the new picture rests it on a surface, or when the new picture needs "
    "it worn, held, bent or opened in another way than the photo shows."
)


class _Handoff(Handoff):
    shot: str


class Answer(BaseModel):
    fits: bool
    why: str = Field(description="One line why.")


@dataclass(frozen=True)
class Fit:
    fits: bool
    why: str


def ask(job: Job, photo: str, shot: str, *, scene: int) -> Fit:
    """Whether the product in `photo` fits the new picture `shot` as posed. An unanswered
    question counts as fits, with a notice."""
    try:
        answer = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=QUESTION.format(shot=shot),
            handoff=_Handoff(shot=shot),
            output=Answer,
            pay_once=True,
            images=[Image(label="The shop photo:", key=photo)],
        )
    except (
        BlockedBySafetyFilter,
        UnusableReply,
        UnreadableImage,
        AnswerTookTooLong,
        OutsideServiceDown,
    ) as error:
        notices.post_notice(
            job,
            notices.POSE_FIT_UNANSWERED,
            f"Scene {scene}: the pose-fit question was not answered ({type(error).__name__}); "
            "the paste went on.",
            Message.Level.PROBLEM,
            scene=scene,
        )
        return Fit(True, "")
    return Fit(answer.fits, answer.why.strip())
