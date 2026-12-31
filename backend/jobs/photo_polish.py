"""Polish a real starting picture while keeping its fitted source on record."""

import logging
from contextlib import nullcontext
from dataclasses import dataclass

from django.db import connection
from PIL import Image as PILImage
from pydantic import BaseModel

from chat.models import Message
from gateway.gateway import call_model, charged_to, edit_picture, unfinished_on_azure
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import as_the_product, notices, on_screen_check, photo_quality, product_look, real_photo
from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .job_locks import POLISH_MEASURE_LOCK, one_at_a_time
from .library import LibraryEntry
from .models import Job, SceneStep

logger = logging.getLogger(__name__)

POLISH_MIN_PRODUCT_PIXELS = 250
PURPOSE = "polish_real_photo"
SIDE_PURPOSE = "pick_same_side"
MOST_SIDE_CANDIDATES = 12
MOST_SAME_SIDE = 4
MOST_SENT = 6
SEARCHING = "the shop's real product in one of the shop's own photos"
ENABLED = "polish_kept_photo"

REQUEST = (
    "Edit image 1, a shop's real photo that is one shot of a video ad. Make it look like a "
    "professionally shot ad photo: soft clean light, natural colour, a tidy uncluttered place, "
    "sharp focus on the product and the people, gentle depth behind them. Keep the product "
    "({product}) exactly as in image 1: the same shape, size, place, angle, colours, lettering "
    "and every part. Keep each person's face, pose, place, size, hair and clothes. Keep the "
    "camera framing. Add no text. One complete, sharp vertical photo."
)

REQUEST_GUIDES = (
    "{images} real {photos} of the same product. Take from {them} only the design: the shape, "
    "the parts and the lettering, wherever image 1 is too small or blurry to show them. Do not "
    "take {their} light, background, water drops or packaging. Invent no part and no lettering "
    "{they} {do} not show."
)

SAME_SIDE_SENTENCE = (
    "{images} the same side of the product as image 1: take that side's parts and lettering "
    "from {them}.{others}"
)

OTHERS_SENTENCE = (
    " The others show other sides: copy nothing from them onto the side image 1 shows."
)

NO_SIDE_SENTENCE = (
    "None of these photos shows the side of the product that image 1 shows. Keep that side as "
    "image 1 shows it: copy no part and no lettering onto it from the other sides."
)

SIDE_INSTRUCTIONS = (
    "The first picture is the shot: one shot of a video ad showing the product. The others are "
    "real photos of the same product, each named by its number. Which of these photos show the "
    "same side of the product as the shot shows (the same face of it turned to the camera, "
    "whatever the angle or distance)? List their numbers, best first. List none if none does."
)

KEPT_LINE = "Kept as the shot, code polishes it before filming."

TOO_FEW_LINE = (
    "The product is only {pixels} real pixels across in it, too few to polish: it can start a "
    "drawing, it can't be kept as the shot."
)

TOO_SMALL_LINE = (
    "The product can't be made out in it, too small to polish: it can start a drawing, it "
    "can't be kept as the shot."
)

POLISHED = (
    "Code polished this picture with the picture model, because library picture {number} "
    "failed the on-screen check ({reason}). The product is now a close copy: compare it with "
    "library picture {number}. use_shop_photo again polishes it again from the photo."
)

NO_SIDE_TOLD = (
    "No clear photo shows this side of the product, so the polish had only the photo itself "
    "for that side."
)

SCENE_POLISHED = (
    "Scene {scene}'s picture was polished from library picture {number}: the product is a "
    "close copy, compare it with picture {number}."
)

NOT_MADE = "The polish could not be made, so the photo is as photographed."

REFUSED = (
    "Nothing was drawn or charged. Library picture {number} failed the on-screen check "
    "({reason}) and its product is only {pixels} real pixels across, too few for the polish to "
    "keep it exact. It can start a drawing (photo_this_way with draw_product_shots).{other}"
)

REFUSED_TOO_SMALL = (
    "Nothing was drawn or charged. Library picture {number} failed the on-screen check "
    "({reason}) and its product can't be made out in it, too small for the polish to keep it "
    "exact. It can start a drawing (photo_this_way with draw_product_shots).{other}"
)


def failed(item: LibraryEntry) -> bool:
    return item.on_screen == on_screen_check.FAILS


def reason(item: LibraryEntry) -> str:
    return " ".join(item.on_screen_note.split()).rstrip(".")


def pixels_across(box: product_look.Box, measured: photo_quality.PhotoMeasure) -> float:
    """Count real pixels on the longest side of the product's bounding box."""
    width = (box.right - box.left) * measured.measured_width
    height = (box.bottom - box.top) * measured.measured_height
    return round(max(width, height) / measured.enlargement, 6)


def product_pixels(job: Job, item: LibraryEntry, *, prepared_only: bool = False) -> float | None:
    """Measure across ads once per failed photo. Zero means the finder saw no product."""
    if not failed(item):
        return None
    from agents.pause import StoppedByPause
    from agents.scene_agent import product_redraw

    measured = photo_quality.measure_file(job, item.file)
    if measured is None:
        return None
    # A caller holding a fit or plan transaction can read the receipt. Only an
    # autocommit caller can publish a reservation before releasing the shared lock.
    durable = not prepared_only and connection.get_autocommit()
    reserved = one_at_a_time(POLISH_MEASURE_LOCK, f"{job.product_id}:{item.file}")
    try:
        with reserved if durable else nullcontext():
            receipt = ModelCall.objects.filter(
                job__product_id=job.product_id,
                purpose=product_look.BOX_PURPOSE,
                handoff__picture=item.file,
                handoff__searching=SEARCHING,
            ).first()
            if receipt is not None:
                if receipt.outcome != ModelCall.Outcome.SUCCEEDED or not receipt.output:
                    return None
                box = product_redraw.found_box(
                    product_look.Found.model_validate(receipt.output).box
                )
            elif not durable:
                return None
            else:
                guides = [
                    each for each in as_the_product.real_photos(job) if each.file != item.file
                ][:3]
                references = [as_the_product.sent_as(job, each).file for each in guides]
                # Shared library analysis belongs to the ad, not the shot's tool call.
                with charged_to(None):
                    box = product_redraw.find(
                        job, item.file, references or [item.file], SEARCHING, try_once=True
                    )
    except StoppedByPause:
        raise
    except Exception as error:
        notices.post_once(
            job,
            notices.POLISH_PRODUCT_NOT_MEASURED,
            f"Library picture {item.number}: the product could not be measured for polish "
            f"({error}).",
        )
        return None
    return 0.0 if box is None else pixels_across(box, measured)


def too_few(job: Job, item: LibraryEntry, *, prepared_only: bool = False) -> float | None:
    pixels = product_pixels(job, item, prepared_only=prepared_only)
    return pixels if pixels is not None and pixels < POLISH_MIN_PRODUCT_PIXELS else None


def _shown_pixels(pixels: float) -> int:
    return min(round(pixels), POLISH_MIN_PRODUCT_PIXELS - 1)


def list_line(job: Job, item: LibraryEntry, *, prepared_only: bool = False) -> str:
    if not failed(item):
        return ""
    pixels = too_few(job, item, prepared_only=prepared_only)
    if pixels is None:
        return KEPT_LINE
    return TOO_FEW_LINE.format(pixels=_shown_pixels(pixels)) if pixels else TOO_SMALL_LINE


def refusal(item: LibraryEntry, pixels: float, other: str = "") -> str:
    template = REFUSED if pixels else REFUSED_TOO_SMALL
    return template.format(
        number=item.number, reason=reason(item), pixels=_shown_pixels(pixels), other=other
    )


def not_kept_why(item: LibraryEntry, pixels: float) -> str:
    if pixels:
        why = f"its product is only {_shown_pixels(pixels)} real pixels across, too few to polish"
    else:
        why = "its product can't be made out in it, too small to polish"
    return f"it failed the on-screen check ({reason(item)}) and {why}"


def request(product: str, guides: int, same_side: int | None = None) -> str:
    prompt = REQUEST.format(product=product)
    if not guides:
        return prompt
    many = guides > 1
    prompt += "\n" + REQUEST_GUIDES.format(
        images=f"Images 2 to {guides + 1} are" if many else "Image 2 is a",
        photos="photos" if many else "photo",
        them="them" if many else "it",
        their="their" if many else "its",
        they="they" if many else "it",
        do="do" if many else "does",
    )
    if same_side == 0:
        return f"{prompt}\n{NO_SIDE_SENTENCE}"
    if same_side:
        same = SAME_SIDE_SENTENCE.format(
            images=f"Images 2 to {same_side + 1} show" if same_side > 1 else "Image 2 shows",
            them="them" if same_side > 1 else "it",
            others=OTHERS_SENTENCE if guides > same_side else "",
        )
        return f"{prompt}\n{same}"
    return prompt


class _ShotAndGuides(Handoff):
    scene_step: int
    shot: str
    numbers: list[int]


class _Sides(BaseModel):
    numbers: list[int]


def _guides(step: SceneStep, fitted: str, item: LibraryEntry) -> tuple[list[str], int | None]:
    from agents.pause import StoppedByPause

    from . import real_pictures

    scene = step.scene
    job = scene.job
    ranked = []
    for candidate in real_pictures.real_pictures(job):
        if candidate.file == item.file:
            continue
        width = real_pictures.real_width(job, candidate)
        if width:
            ranked.append((width, candidate))
    ranked.sort(key=lambda pair: (-pair[0], pair[1].number))
    candidates: dict[int, str] = {}
    for _, candidate in ranked:
        file = as_the_product.sent_as(job, candidate).file
        if file not in candidates.values() and file != fitted and file != item.file:
            candidates[candidate.number] = file
        if len(candidates) == MOST_SIDE_CANDIDATES:
            break
    if not candidates:
        return [], 0
    try:
        earlier = step.tool_call.model_calls.filter(
            purpose=SIDE_PURPOSE,
            handoff__scene_step=step.pk,
        ).last()
        if earlier is not None:
            if earlier.outcome != ModelCall.Outcome.SUCCEEDED or not earlier.output:
                raise ValueError("the earlier side look could not be confirmed")
            sides = _Sides.model_validate(earlier.output)
        else:
            sides = call_model(
                job=job,
                purpose=SIDE_PURPOSE,
                instructions=SIDE_INSTRUCTIONS,
                handoff=_ShotAndGuides(scene_step=step.pk, shot=fitted, numbers=list(candidates)),
                output=_Sides,
                pay_once=True,
                single_attempt=True,
                save_intent=True,
                images=[
                    Image("The shot", fitted),
                    *(Image(f"Photo {number}", file) for number, file in candidates.items()),
                ],
            )
    except StoppedByPause:
        raise
    except Exception as error:
        notices.post_notice(
            job,
            notices.POLISH_SIDE_NOT_LOOKED,
            f"Scene {scene.number}: the polish used the clearest photos because their sides "
            f"couldn't be checked ({error}).",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
        return list(candidates.values())[:MOST_SENT], None
    same = [number for number in dict.fromkeys(sides.numbers) if number in candidates]
    first = same[:MOST_SAME_SIDE]
    order = first + [number for number in candidates if number not in same]
    return [candidates[number] for number in order[:MOST_SENT]], len(first)


@dataclass(frozen=True)
class Shot:
    file: str
    note: str = ""
    form: dict[str, object] | None = None


def enabled(step: SceneStep) -> bool:
    return any(source.get(ENABLED) is True for source in step.pictures_sent)


def for_step(step: SceneStep, fitted: str, item: LibraryEntry) -> Shot:
    return polish(step, fitted, item) if enabled(step) else Shot(fitted)


def polish(step: SceneStep, fitted: str, item: LibraryEntry) -> Shot:
    """Polish the photo at most once per step. Otherwise keep the fit."""
    if not failed(item) or too_few(step.scene.job, item) is not None:
        return Shot(fitted)
    from agents.pause import StoppedByPause

    scene = step.scene
    job = scene.job
    try:
        earlier = step.tool_call.model_calls.filter(
            purpose=PURPOSE, handoff__details__scene_step=step.pk
        ).last()
        no_side = False
        if earlier is not None and not unfinished_on_azure(earlier):
            if earlier.outcome != ModelCall.Outcome.SUCCEEDED or not earlier.output:
                raise ValueError("the earlier polish could not be confirmed")
            key = str(earlier.output["file"])
            no_side = earlier.handoff["details"]["no_same_side"]
        else:
            guides, same = _guides(step, fitted, item)
            no_side = same == 0
            key = edit_picture(
                job=job,
                purpose=PURPOSE,
                prompt=request(job.product.product_name or "the product", len(guides), same),
                pictures=[fitted, *guides],
                keep_shape=True,
                details={"scene_step": step.pk, "no_same_side": no_side},
                single_attempt=True,
            )
        edited = real_photo.opened_or_raise(
            key, real_photo.PixelsNotPasted, "the polished picture"
        ).convert("RGB")
        if edited.size != (FRAME_WIDTH, FRAME_HEIGHT):
            edited = edited.resize((FRAME_WIDTH, FRAME_HEIGHT), PILImage.Resampling.LANCZOS)
        key = real_photo.save_picture(
            edited, "polished.png", checkpoint_key=f"polished-scene-step-{step.pk}.png"
        )
    except StoppedByPause:
        raise
    except Exception:
        logger.exception("Polish of library picture %s failed", item.number)
        notices.post_notice(
            job,
            notices.POLISH_NOT_MADE,
            f"Scene {scene.number}: library picture {item.number} was not polished, "
            "so it is as photographed.",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
        return Shot(fitted, NOT_MADE, {"polish_failed": True})
    notices.post_notice(
        job,
        notices.PHOTO_POLISHED,
        f"Scene {scene.number}: library picture {item.number} was polished after "
        f"failing the on-screen check ({reason(item)}).",
        Message.Level.INFO,
        scene=scene.number,
    )
    note = POLISHED.format(number=item.number, reason=reason(item))
    if no_side:
        note += " " + NO_SIDE_TOLD
    return Shot(
        key,
        note,
        {
            "polished_from": item.number,
            "unpolished_file": fitted,
            "polish_reason": reason(item),
        },
    )
