"""Check whether the real product can be pasted into a scene in its photographed pose."""

import json

from pydantic import BaseModel, StrictBool, ValidationError

from adforge.retry import OutsideServiceDown
from gateway.gateway import UnreadableImage, call_model, charged_to
from gateway.models import ModelCall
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
from .job_locks import POSE_FIT_LOCK, one_at_a_time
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
    key = json.dumps((str(job.pk), photo, shot))
    with one_at_a_time(POSE_FIT_LOCK, key), charged_to(None):
        return _ask(job, photo, shot, scene=scene)


def _ask(job: Job, photo: str, shot: str, *, scene: int) -> str | None:
    handoff = PoseHandoff(shot=shot)
    picture = Image(label=PHOTO_LABEL, key=photo)
    receipts = ModelCall.objects.filter(
        job=job,
        purpose=PURPOSE,
        handoff=handoff.model_dump(mode="json"),
        images=[{"label": picture.label, "key": picture.key}],
    )
    receipt = receipts.last()
    try:
        if receipt is None:
            answer = call_model(
                job=job,
                purpose=PURPOSE,
                instructions=QUESTION.format(shot=shot),
                handoff=handoff,
                output=PoseAnswer,
                images=[picture],
                single_attempt=True,
                save_intent=True,
            )
        elif receipt.outcome == ModelCall.Outcome.SUCCEEDED:
            answer = PoseAnswer.model_validate(receipt.output)
        else:
            # Once an intent is saved, the provider may have received the question. A failed
            # or interrupted ask permits the paste without sending the same request again.
            failure = (
                "previous request interrupted"
                if receipt.outcome == ModelCall.Outcome.STARTED
                else receipt.error.partition(":")[0]
            )
            _unanswered(job, scene=scene, failure=failure, receipt=receipt, photo=photo)
            return None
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
        ValidationError,
    ) as error:
        # Loading a missing or unreadable photo creates no receipt. It can be checked when
        # the photo becomes readable again without risking a duplicate provider request.
        _unanswered(
            job, scene=scene, failure=type(error).__name__, receipt=receipts.last(), photo=photo
        )
        return None


def _unanswered(
    job: Job, *, scene: int, failure: str, receipt: ModelCall | None, photo: str
) -> None:
    question = f"pose check {receipt.pk}" if receipt else f"pose check for {photo}"
    notices.post_once(
        job,
        notices.POSE_FIT_UNANSWERED,
        f"Scene {scene}: the {question} was unanswered ({failure}); the paste can proceed.",
        scene=scene,
    )
