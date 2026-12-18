"""Whether a real picture's product already has the ad's colour (spec #1806 Piece 14;
prototype).

Before code asks the picture model to repaint the product's colour in a drawing around a real
picture, a vision model looks at the picture next to the ad's colour words (and a picture in
that colour, when the library has one) and answers same, different or not_sure. Only
"different" repaints; anything else, a failed call included, keeps the photo as it is. Paid
once per job, picture and ad colour."""

import logging
from typing import Literal

from pydantic import BaseModel, Field

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import (
    BlockedBySafetyFilter,
    Handoff,
    Image,
    ModelRequestFailed,
    UnusableReply,
)

from . import notices
from .library import LibraryEntry
from .models import Job

logger = logging.getLogger(__name__)

PURPOSE = "look_at_product_colour"

# The spec's question (Piece 14), word for word.
INSTRUCTIONS = """You are shown a photo of a shop's product, named in product_name, and the \
colour the ad shows the product in, in ad_colour. When a second picture is sent, it shows the \
product in the ad's colour. Look only at the product itself, not at people, clothes, the room \
or the light.
colour: "same" when the product in the photo already has the ad's colour. The ad's colour may \
name more than one look or mode of the same product: the photo showing any one of them is \
"same". A lighter or darker shade from light or shadow is "same". "different" only when the \
product in the photo is plainly another colour than the ad's, the way a shop sells one product \
in several colours. "not_sure" in every other case, also when the product's colour can't be \
made out."""

type Look = Literal["same", "different", "not_sure"]


class _HandOff(Handoff):
    product_name: str
    ad_colour: str


class _Answer(BaseModel):
    colour: Look = Field(description="same, different or not_sure.")


def ad_colour_words(colour: str) -> str:
    """A colour entry such as `green-with-lights;-red-and-cream` in plain words."""
    looks = [part.strip(" -").replace("-", " ") for part in colour.split(";")]
    return " or ".join(look for look in looks if look)


def look(job: Job, item: LibraryEntry, colour: str, reference_file: str | None) -> Look | None:
    """The vision model's answer for `item` against the ad's `colour`; None when the call
    failed or was refused."""
    images = [Image("Photo", item.file)]
    if reference_file is not None:
        images.append(Image("Picture in the ad's colour", reference_file))
    try:
        answer = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=_HandOff(
                product_name=job.product.product_name or "the product",
                ad_colour=ad_colour_words(colour),
            ),
            output=_Answer,
            images=images,
            pay_once=True,
        )
    except (
        UnusableReply,
        OutsideServiceDown,
        UnreadableImage,
        BlockedBySafetyFilter,
        ModelRequestFailed,
    ) as error:
        logger.warning("Job %s: colour look at item %s failed (%s)", job.pk, item.number, error)
        return None
    return answer.colour


def repaints(
    job: Job, item: LibraryEntry, colour: str, reference_file: str | None, scene: int
) -> bool:
    """Whether code repaints `item`'s product to `colour`: only when the model sees another
    colour. not_sure and a failed call keep the photo, with a developer notice."""
    answer = look(job, item, colour, reference_file)
    if answer == "different":
        return True
    if answer != "same":
        why = "the model was not sure" if answer == "not_sure" else "the look failed"
        notices.post_notice(
            job,
            notices.COLOUR_KEPT_UNSURE,
            f"Scene {scene}: library item {item.number}'s colour ({item.colour}) was kept "
            f"against the ad's colour ({colour}) because {why}.",
            Message.Level.INFO,
            scene=scene,
        )
    return False
