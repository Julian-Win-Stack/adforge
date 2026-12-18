"""Check a shop photo's colour before asking the picture model to change it."""

from typing import Literal

from pydantic import BaseModel

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import BlockedBySafetyFilter, Handoff, Image, ModelRequestFailed, UnusableReply

from . import library_items, notices, product_options
from .draw_around import ColourChange
from .library import LibraryEntry
from .models import Scene

PURPOSE = "look_at_product_colour"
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


class _Question(Handoff):
    product_name: str
    ad_colour: str


class _Answer(BaseModel):
    colour: Literal["same", "different", "not_sure"]


def words(colour: str) -> str:
    return " or ".join(
        look for part in colour.split(";") if (look := part.strip(" -").replace("-", " "))
    )


def change_for(scene: Scene, photo: LibraryEntry, colour: str) -> ColourChange | None:
    if colour in ("", "none", photo.colour) or photo.colour in ("", "none"):
        return None
    job = scene.job
    reference = next(
        (
            entry.file
            for entry in product_options.usable(job, library_items.originals(job))
            if entry.colour == colour and library_items.is_original_shop_photo(entry)
        ),
        None,
    )
    images = [Image("Shop photo", photo.file)]
    if reference:
        images.append(Image("Picture in the ad's colour", reference))
    product = job.product.product_name or "product"
    target = words(colour)
    reason = "the model was not sure"
    try:
        answer = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=_Question(product_name=product, ad_colour=target),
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
        reason = f"the look failed ({error})"
    else:
        if answer.colour == "same":
            return None
        if answer.colour == "different":
            return ColourChange(product, target, words(photo.colour), reference)
    notices.post_notice(
        job,
        notices.COLOUR_KEPT_UNSURE,
        f"Scene {scene.number}: library item {photo.number}'s colour was kept against "
        f"the ad's colour ({target}) because {reason}.",
        Message.Level.INFO,
        scene=scene.number,
    )
    return None
