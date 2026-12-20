"""Check what a drawn shot can copy from its one shop photo."""

import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Self

from pydantic import BaseModel, StrictBool, field_validator, model_validator

from chat.models import Message, Session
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
the shot's camera sees, a few words), unseen_side (true or false), why (one short sentence).
A second question, apart from sides. Does the shot show the product opened up or taken apart in
a way this photo does not show at all: its inside, what is under a lid or cap, what is inside a
closed box or pack, or its contents out of it? A product only cropped by the photo's edge, or
worn, held, standing or lying in a new way, is not a reason.
Answer: hidden_state (true or false), what_hidden (a few words, empty when false)."""
UNSEEN = (
    "Scene {scene}: the shot's camera sees {needs}, and library photo {photo} shows {shows} "
    "({why}). The picture model draws only the sides its one photo shows, so it would make "
    "that side up."
)
HIDDEN = (
    "Scene {scene}: the shot shows {what_hidden}, and library photo {photo} does not show "
    "that at all. The picture model draws only what its one photo shows, so it would make "
    "that up."
)
DIRECTIONS = (
    "Turn the camera or change the action to what a photo shows, name in photo_this_way "
    "a photo that shows it, or tell that moment without the product in frame. If the "
    "shop owner asked for this shot in their own words, quote them in owner_asked_for "
    "and it is drawn; then tell the owner in one line that the product in that shot is "
    "guessed. The shop's real photos by side: {sides}."
)
OWNER_LINE = (
    "Scene {scene} was drawn as the owner asked. Library photo {photo} may not show "
    "everything that shot shows, so part of the product in it may be guessed. Tell the "
    "owner so in one line."
)
QUOTE_NOT_FOUND = (
    "Scene {scene}: the words in owner_asked_for were not found in the owner's messages."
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
    # Receipts written before the second question only have the four side fields.
    hidden_state: StrictBool = False
    what_hidden: str = ""

    @field_validator("what_hidden")
    @classmethod
    def _hidden_line(cls, value: str) -> str:
        return " ".join(value.split())

    @model_validator(mode="after")
    def _explain_hidden_state(self) -> Self:
        if self.hidden_state and not self.what_hidden:
            raise ValueError("the side check did not name the hidden state")
        return self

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


@dataclass(frozen=True)
class Finding:
    scene: int
    kind: notices.Kind
    line: str

    @property
    def owner_asked(self) -> bool:
        return self.kind == notices.SHOT_DRAWN_ON_OWNER_REQUEST

    def record(self, job: Job) -> None:
        notices.post_notice(job, self.kind, self.line, Message.Level.INFO, scene=self.scene)


def owner_request(
    session: Session | None, quote: str, *, through: int | None, scene: int, photo: int
) -> Finding | None:
    from agents.owner_quotes import whole_sentence_sources

    if not quote.strip():
        return None
    if (
        session is not None
        and next(whole_sentence_sources(session, quote, through=through), None) is not None
    ):
        return Finding(
            scene,
            notices.SHOT_DRAWN_ON_OWNER_REQUEST,
            OWNER_LINE.format(scene=scene, photo=photo),
        )
    return Finding(scene, notices.SHOT_OWNER_QUOTE_NOT_FOUND, QUOTE_NOT_FOUND.format(scene=scene))


def refusals(scene: int, photo: int, answer: SideAnswer | None) -> list[Finding]:
    if answer is None:
        return []
    found = []
    if answer.unseen_side:
        found.append(
            Finding(scene, notices.SHOT_SIDE_NOT_IN_PHOTO, refusal_line(scene, photo, answer))
        )
    if answer.hidden_state:
        found.append(
            Finding(
                scene,
                notices.SHOT_HIDDEN_STATE_NOT_IN_PHOTO,
                HIDDEN.format(scene=scene, photo=photo, what_hidden=answer.what_hidden),
            )
        )
    return found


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


def fallback_refusal(job: Job, lines: list[str]) -> str:
    return "\n".join([*lines, FALLBACK_WAYS.format(sides=sides_line(job))])
