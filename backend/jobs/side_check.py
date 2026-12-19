"""Ask whether a shot needs a side its one source photo never shows."""

import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from pydantic import BaseModel, StrictBool, field_validator

from gateway.gateway import call_model, charged_to
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import notices, product_card, real_pictures
from .job_locks import SHOT_SIDE_CHECK_LOCK, one_at_a_time
from .library import LibraryEntry
from .models import Job

PURPOSE = "shot_side_check"
PHOTO_LABEL = "The shop photo"
QUESTION = """A video ad shot will show this product: {product}.
The shot, in the planner's words: "{shot}"
The picture is the one shop photo the shot will be drawn from. The picture model copies the
product from this photo. It can change the person, the pose, the place and the distance, and
it can turn the product part of the way (a three-quarter view of a side the photo shows
straight on is fine). It cannot know what a side looks like when the photo does not show that
side at all.
Does the shot's camera see a side of the product that this photo does not show at all (for
example the back when the photo shows the front, the other ear's side of a headset, the other
face of a two-faced product)?
Answer: photo_shows (the side or sides this photo shows, a few words), shot_needs (the side
the shot's camera sees, a few words), unseen_side (true or false), why (one short sentence)."""
UNSEEN = (
    "Scene {scene}: the shot's camera sees {needs}, and library photo {photo} shows {shows} "
    "({why}). The picture model draws only the sides its one photo shows, so it would make "
    "that side up."
)
DIRECTIONS = (
    "Turn the camera or change the action to a side a photo shows, or name in photo_this_way "
    "a photo of the side the shot needs. The shop's real photos by side: {sides}."
)
WAYS = f"Nothing was drawn and nothing was charged. {DIRECTIONS}"
FALLBACK_WAYS = f"The fallback was not drawn. {DIRECTIONS}"
SIDE_LABEL = "{side}: {numbers}"
UNLABELLED = "not labelled"
NO_PHOTOS = "none"
_worker_pickup: ContextVar[bool] = ContextVar("side_check_worker_pickup", default=False)


@contextmanager
def worker_pickup(resumed: bool) -> Iterator[None]:
    token = _worker_pickup.set(resumed)
    try:
        yield
    finally:
        _worker_pickup.reset(token)


def is_worker_pickup() -> bool:
    return _worker_pickup.get()


class SideHandoff(Handoff):
    product: str
    shot: str


class SideAnswer(BaseModel):
    photo_shows: str
    shot_needs: str
    unseen_side: StrictBool
    why: str

    @field_validator("photo_shows", "shot_needs", "why")
    @classmethod
    def _one_line(cls, value: str) -> str:
        line = " ".join(value.split())
        if not line:
            raise ValueError("the side check left a field blank")
        return line


def ask(job: Job, photo: str, shot: str, *, scene: int) -> SideAnswer | None:
    """Ask at most once for these pixels and words. An unanswered check permits the draw."""
    from agents.pause import StoppedByPause

    handoff = SideHandoff(product=product_card.card_of(job).name, shot=shot)
    key = json.dumps((str(job.product_id), photo, handoff.model_dump(mode="json")))
    picture = Image(label=PHOTO_LABEL, key=photo)
    with one_at_a_time(SHOT_SIDE_CHECK_LOCK, key), charged_to(None):
        receipts = ModelCall.objects.filter(
            job__product_id=job.product_id,
            purpose=PURPOSE,
            handoff=handoff.model_dump(mode="json"),
            images=[{"label": picture.label, "key": picture.key}],
        )
        receipt = receipts.last()
        try:
            if receipt is None:
                return call_model(
                    job=job,
                    purpose=PURPOSE,
                    instructions=QUESTION.format(product=handoff.product, shot=handoff.shot),
                    handoff=handoff,
                    output=SideAnswer,
                    images=[picture],
                    single_attempt=True,
                    save_intent=True,
                )
            if receipt.outcome == ModelCall.Outcome.SUCCEEDED:
                return SideAnswer.model_validate(receipt.output)
            failure = (
                "previous request interrupted"
                if receipt.outcome == ModelCall.Outcome.STARTED
                else receipt.error.partition(":")[0]
            )
        except StoppedByPause:
            raise
        except Exception as error:
            failure = type(error).__name__
            receipt = receipts.last()
        source = f"request {receipt.pk}" if receipt is not None else f"photo {photo}"
        notices.post_once(
            job,
            notices.SIDE_CHECK_UNANSWERED,
            f"Scene {scene}: side check for {source} was unanswered ({failure}); "
            "drawing can proceed.",
        )
        return None


def refusal_line(scene: int, photo: int, answer: SideAnswer) -> str:
    return UNSEEN.format(
        scene=scene,
        photo=photo,
        **{
            "needs": answer.shot_needs,
            "shows": answer.photo_shows,
            "why": answer.why,
        },
    )


def sides_line(job: Job, *, inventory: Iterable[LibraryEntry] | None = None) -> str:
    """The ad's usable original real photos, grouped by their library side label."""
    sides: dict[str, list[str]] = {}
    for photo in sorted(
        real_pictures.real_pictures(job, inventory=inventory), key=lambda item: item.number
    ):
        side = photo.side if photo.side and photo.side != "none" else UNLABELLED
        sides.setdefault(side, []).append(str(photo.number))
    return (
        "; ".join(
            SIDE_LABEL.format(side=side, numbers=", ".join(numbers))
            for side, numbers in sides.items()
        )
        or NO_PHOTOS
    )


def refusal(job: Job, lines: list[str], *, inventory: Iterable[LibraryEntry] | None = None) -> str:
    return "\n".join([*lines, WAYS.format(sides=sides_line(job, inventory=inventory))])


def fallback_refusal(job: Job, line: str) -> str:
    return f"{line}\n{FALLBACK_WAYS.format(sides=sides_line(job))}"
