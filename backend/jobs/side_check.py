"""Prototype fix 9, item 6 (Julian, Dec 18 2026 10:24-10:29 PM PT: "somehow we need to make sure
that the agent engineer the scene to film in the direction where we know how the product looks
like", loosened: "this is being too strict"). Before a product shot is drawn from its one shop
photo, one vision call asks whether the shot's camera sees a side of the product that the photo
does not show AT ALL (the back when the photo shows the front, the other ear's side, the other
face of a two-faced product). A part turn passes. Tested by hand 44 of 45 (fix-9 test T9, Part
A). An unanswered question never refuses."""

from dataclasses import dataclass

from pydantic import BaseModel

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter, Handoff, Image, UnusableReply

from . import as_the_product, notices
from .models import Job

PURPOSE = "shot_side_check"
# The tested words (T9 Part A), word for word, with {product} and {shot} filled.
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
    "({why}). The picture model draws only the sides its one photo shows, so it would make that "
    "side up."
)
WAYS = (
    "Nothing was drawn and nothing was charged. Turn the camera or change the action to a side "
    "a photo shows, or name in photo_this_way a photo of the side the shot needs. The shop's "
    "real photos by side: {sides}."
)


class _Handoff(Handoff):
    product: str
    shot: str


class Answer(BaseModel):
    photo_shows: str
    shot_needs: str
    unseen_side: bool
    why: str


@dataclass(frozen=True)
class Side:
    unseen: bool
    shows: str
    needs: str
    why: str


def ask(job: Job, photo: str, product: str, shot: str, *, scene: int) -> Side:
    """Whether the shot `shot` films a side of the product the photo `photo` does not show at
    all. An unanswered question counts as shown, with a notice."""
    try:
        answer = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=QUESTION.format(product=product, shot=shot),
            handoff=_Handoff(product=product, shot=shot),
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
        FileNotFoundError,
    ) as error:
        notices.post_notice(
            job,
            notices.SIDE_CHECK_UNANSWERED,
            f"Scene {scene}: the side question was not answered ({type(error).__name__}); the "
            "shot was drawn.",
            Message.Level.PROBLEM,
            scene=scene,
        )
        return Side(False, "", "", "")
    return Side(
        answer.unseen_side,
        answer.photo_shows.strip(),
        answer.shot_needs.strip(),
        answer.why.strip().rstrip("."),
    )


def sides_line(job: Job) -> str:
    """The shop's real photos by the side the library labels give them, e.g.
    "front: 3, 10; side: 4, 7; back: 5"."""
    by_side: dict[str, list[int]] = {}
    for item in as_the_product.real_photos(job):
        side = item.side if item.side and item.side != "none" else "not labelled"
        by_side.setdefault(side, []).append(item.number)
    return "; ".join(
        f"{side}: {', '.join(map(str, sorted(numbers)))}" for side, numbers in by_side.items()
    )


def refusal(job: Job, scene: int, photo: int, side: Side) -> str:
    """What the Producer is told for one shot, with a notice."""
    line = UNSEEN.format(
        scene=scene,
        needs=side.needs or "another side",
        photo=photo,
        shows=side.shows or "another side",
        why=side.why or "a side the photo does not show",
    )
    notices.post_notice(job, notices.SHOT_SIDE_NOT_IN_PHOTO, line, Message.Level.INFO, scene=scene)
    return line
