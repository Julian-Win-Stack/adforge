"""Prepare a square product crop and ask the picture model to put the repair back."""

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from django.conf import settings
from PIL import Image, ImageDraw

from chat.models import Message
from gateway.gateway import edit_picture, picture_service_for
from gateway.types import BlockedBySafetyFilter, RefusedForMoney
from jobs import joined_pages, notices, product_look
from jobs.models import Job

from . import product_redraw

ZOOM = "zoom"
ZOOM_PURPOSE = "fix_part_zoom"
PUT_BACK_PURPOSE = "fix_part_put_back"
LINE_WIDTH, ZOOM_LINE = 1152, 500
ZOOM_ROOM = 1.6
SMALLEST_CUT = 320
PATCH_SIDE = 1024
RED = (255, 0, 0)
RED_LINE = 6
MOST_SENDS = 3

ZOOM_SIZE = "Keep the product at the same place, the same size and the same angle."
PUT_BACK_SIZE = (
    "Keep the product exactly the size it has in picture 2 at the box's size: "
    "no bigger and no smaller than it was in picture 1."
)
ZOOM_WORDS = (
    "Picture 1 is a close-up cut from a larger photo. Picture 2 is a real photo of "
    "the product, seen from the same side.\n"
    "Change only this part of the product in picture 1: {part}. Make it match picture 2.\n"
    f"Keep every other part of the product exactly as it is in picture 1. {ZOOM_SIZE}\n"
    "Copy only the product from picture 2, not the people, loose items or room around it. "
    "Write no word or mark that picture 2 does not show.\n"
    "Everything else in picture 1 stays exactly as it is."
)
PUT_BACK_WORDS = (
    "Picture 1 is a finished photo with a red box drawn on it. Picture 2 is a corrected "
    "close-up of the area inside the red box.\n"
    "Put picture 2 into the red box of picture 1, at the box's size, so everything inside "
    "the box looks exactly as in picture 2.\n"
    f"{PUT_BACK_SIZE}\n"
    "Remove the red box line. Blend the border so no edge shows.\n"
    "Everything outside the box stays exactly as it is: the people and their faces, "
    "the room, the light, the framing."
)

type Route = Literal["openai", "azure"]


@dataclass(frozen=True)
class Sources:
    crop: str
    outlined: str


class ZoomRefused(BlockedBySafetyFilter):
    """Azure refused a step for which the direct OpenAI route was exhausted."""


def cut_for(
    size: tuple[int, int], box: product_look.Box
) -> tuple[tuple[int, int, int, int] | None, str]:
    """Find a square around the whole visible product and explain the routing decision."""
    width, height = size
    if not (0 <= box.left < box.right <= 1 and 0 <= box.top < box.bottom <= 1):
        return None, "no_square"
    x0, y0, x1, y1 = box.left * width, box.top * height, box.right * width, box.bottom * height
    longer = max(x1 - x0, y1 - y0)
    across = longer * LINE_WIDTH / width
    if across >= ZOOM_LINE or math.isclose(across, ZOOM_LINE):
        return None, "at_or_over_zoom_line"

    left, top, right, bottom = math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)
    minimum = max(right - left, bottom - top)
    side = min(max(math.ceil(longer * ZOOM_ROOM), SMALLEST_CUT, minimum), width, height)
    if side < minimum:
        return None, "no_square"
    x = _corner(left, right, side, width)
    y = _corner(top, bottom, side, height)
    return (x, y, x + side, y + side), "under_zoom_line"


def _corner(start: int, end: int, side: int, span: int) -> int:
    centre = (start + end) / 2
    return max(0, end - side, min(round(centre - side / 2), start, span - side))


def prepare(picture: Image.Image, cut: tuple[int, int, int, int]) -> Sources:
    patch = picture.crop(cut).resize((PATCH_SIDE, PATCH_SIDE), Image.Resampling.LANCZOS)
    return Sources(
        product_redraw._save(patch, "part-fix-crop.png"),
        outlined_picture(picture, cut),
    )


def outlined_picture(picture: Image.Image, cut: tuple[int, int, int, int]) -> str:
    outlined = picture.copy()
    left, top, right, bottom = cut
    ImageDraw.Draw(outlined).rectangle(
        (left, top, right - 1, bottom - 1), outline=RED, width=RED_LINE
    )
    return product_redraw._save(outlined, "part-fix-outline.png")


def draw(
    job: Job,
    sources: Sources,
    *,
    photo: str,
    part: str,
    size_first: bool,
    picture_size: str,
    scene: int | None,
    record: dict[str, Any],
    edit: Callable[..., str] = edit_picture,
    alone: joined_pages.Alone | None = None,
) -> str:
    """Return the put-back edit, recording the actual route and refusals for each step."""
    zoom_prompt = ZOOM_WORDS.format(part=part)
    back_prompt = PUT_BACK_WORDS
    if size_first:
        zoom_prompt = _size_first(zoom_prompt, ZOOM_SIZE)
        back_prompt = _size_first(back_prompt, PUT_BACK_SIZE)
    if alone is not None:
        zoom_prompt, back_prompt = alone.edit(zoom_prompt), alone.said(back_prompt)
    return draw_pair(
        job,
        sources,
        photo=photo,
        prompts=(zoom_prompt, back_prompt),
        purposes=(ZOOM_PURPOSE, PUT_BACK_PURPOSE),
        picture_size=picture_size,
        scene=scene,
        record=record,
        edit=edit,
    )


def draw_pair(
    job: Job,
    sources: Sources,
    *,
    photo: str,
    prompts: tuple[str, str],
    purposes: tuple[str, str],
    picture_size: str,
    scene: int | None,
    record: dict[str, Any],
    edit: Callable[..., str] = edit_picture,
) -> str:
    """Run the crop edit and put-back with the same provider policy for both uses."""
    zoom_prompt, back_prompt = prompts
    zoom_purpose, back_purpose = purposes
    steps: dict[str, Any] = {}
    record["steps"] = steps
    corrected = _send(
        job,
        zoom_purpose,
        zoom_prompt,
        [sources.crop, photo],
        size=f"{PATCH_SIDE}x{PATCH_SIDE}",
        scene=scene,
        steps=steps,
        edit=edit,
    )
    return put_back(
        job,
        sources.outlined,
        corrected,
        purpose=back_purpose,
        prompt=back_prompt,
        size=picture_size,
        scene=scene,
        steps=steps,
        edit=edit,
    )


def put_back(
    job: Job,
    outlined: str,
    corrected: str,
    *,
    purpose: str,
    prompt: str,
    size: str,
    scene: int | None,
    steps: dict[str, Any],
    edit: Callable[..., str] = edit_picture,
) -> str:
    """Put an already drawn repair piece back using the same image routes."""
    return _send(
        job, purpose, prompt, [outlined, corrected], size=size, scene=scene, steps=steps, edit=edit
    )


def _size_first(prompt: str, sentence: str) -> str:
    remaining = prompt.replace(sentence, "", 1).replace(" \n", "\n").replace("\n\n", "\n")
    return f"{sentence}\n{remaining}"


def _send(
    job: Job,
    purpose: str,
    prompt: str,
    pictures: list[str],
    *,
    size: str,
    scene: int | None,
    steps: dict[str, Any],
    edit: Callable[..., str],
) -> str:
    refused: list[dict[str, str]] = []
    record: dict[str, Any] = {"drawn_on": None, "refused": refused}
    steps[purpose] = record
    start = picture_service_for(job)
    routes: tuple[Route, ...] = (
        ("openai", "azure") if start == "openai" and settings.AZURE_PICTURES_KEY else (start,)
    )
    for route in routes:
        if route == "azure" and len(refused) == MOST_SENDS:
            notices.post_notice(
                job,
                notices.PART_FIX_ZOOM_TO_AZURE,
                f"The OpenAI filter refused {purpose} three times. Trying Azure OpenAI.",
                Message.Level.INFO,
                scene=scene,
            )
        for _ in range(MOST_SENDS):
            try:
                made = edit(
                    job=job,
                    purpose=purpose,
                    prompt=prompt,
                    pictures=pictures,
                    size=size,
                    quality="high",
                    moderation="low" if route == "openai" else None,
                    single_attempt=True,
                    picture_service=route,
                )
            except RefusedForMoney:
                if route != "openai" or not settings.AZURE_PICTURES_KEY:
                    raise
                record["openai_out_of_money"] = True
                break
            except BlockedBySafetyFilter as error:
                stage = "output" if error.of_what_was_made else "input"
                refused.append({"route": route, "stage": stage})
                notices.post_notice(
                    job,
                    notices.PART_FIX_ZOOM_STEP_REFUSED,
                    f"The {route} safety filter refused the {stage} of {purpose}.",
                    Message.Level.INFO,
                    scene=scene,
                )
            else:
                record.update(drawn_on=route, file=made)
                return made

    if routes[-1] == "azure":
        raise ZoomRefused(f"Azure OpenAI's safety filter refused {purpose}.")
    raise BlockedBySafetyFilter(
        f"OpenAI refused {purpose} and Azure OpenAI is unavailable.",
        of_what_was_made=refused[-1]["stage"] == "output",
    )
