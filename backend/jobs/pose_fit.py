"""Check whether the real product can be pasted into a scene in its photographed pose."""

from pydantic import BaseModel, StrictBool

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Handoff,
    Image,
    ModelRequestFailed,
    RefusedForMoney,
    UnusableReply,
)

from . import notices
from .models import Job

PURPOSE = "pose_fit"
QUESTION = (
    "This is a shop photo of a product. It will be cut out and placed into a new picture pixel "
    "for pixel: same tilt, same shape, nothing bent, turned or opened. The new picture: {shot}\n"
    'Can the product be in that picture exactly as it is in this photo? Answer "fits" true or '
    "false and one line why. It does not fit when the photo shows it floating or leaning with "
    "nothing holding it and the new picture rests it on a surface, or when the new picture needs "
    "it worn, held, bent or opened in another way than the photo shows."
)
PHOTO_LABEL = "The shop photo"


class PoseHandoff(Handoff):
    shot: str


class PoseAnswer(BaseModel):
    fits: StrictBool
    why: str


def ask(job: Job, photo: str, shot: str, *, scene: int) -> str | None:
    """Return the reason a pose cannot be pasted, or None when the paste can go ahead."""
    try:
        answer = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=QUESTION.format(shot=shot),
            handoff=PoseHandoff(shot=shot),
            output=PoseAnswer,
            images=[Image(label=PHOTO_LABEL, key=photo)],
            pay_once=True,
            single_attempt=True,
        )
        why = " ".join(answer.why.split())
        if not why:
            raise UnusableReply("Missing pose reason", input_tokens=0, output_tokens=0)
        return None if answer.fits else why
    except (
        AnswerTookTooLong,
        BlockedBySafetyFilter,
        FileNotFoundError,
        ModelRequestFailed,
        OutsideServiceDown,
        RefusedForMoney,
        UnreadableImage,
        UnusableReply,
    ) as error:
        notices.post_notice(
            job,
            notices.POSE_FIT_UNANSWERED,
            f"Scene {scene}: the pose check was unanswered ({type(error).__name__}); "
            "the paste can proceed.",
            Message.Level.PROBLEM,
            scene=scene,
        )
        return None
