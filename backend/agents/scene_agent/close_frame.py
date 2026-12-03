"""Preview the exact free crop a pinned product shot will use."""

import math
from typing import ClassVar

from pydantic import Field

from agents.loop import Tool
from agents.models import ToolCall
from chat.models import Message
from gateway.creatify_adapter import PORTRAIT_CLIP_WIDTH
from gateway.models import ModelCall
from gateway.types import Image
from jobs import notices, real_photo
from jobs.models import ProducedItem, Scene, SceneAgentRun

from . import lifecycle
from .photos import SelectedPhoto, evidence_photos
from .still_shot import ClosePixels, crop_with_pixels


class ShowCloseFrame(Tool):
    """Show the exact close frame for a pinned product zoom without a paid call. Look at
    the whole product and the crop before using the same picture, centre and closeness in
    film_silent. Preview again if any of them change."""

    name: ClassVar[str] = "show_close_frame"
    picture: int | None = Field(
        default=None, description="Starting picture ID; omit for the current working picture."
    )
    crop_x: int = Field(default=50, ge=0, le=100, description="Crop centre from the left, in %.")
    crop_y: int = Field(default=50, ge=0, le=100, description="Crop centre from the top, in %.")
    closeness: float = Field(
        ge=1.5, le=2.5, description="How many times closer than the whole frame."
    )


def close_frame_images(
    scene: Scene, picture: ProducedItem, x: int, y: int, closeness: float
) -> tuple[list[Image], str]:
    source = _detail_source(scene, (picture.sent or {}).get("form") or {}, evidence_photos(picture))
    cut = crop_with_pixels(picture.file, x, y, closeness=closeness, source=source)
    images = [
        Image(label=f"Whole starting picture {picture.pk}", key=picture.file),
        Image(label=_label(picture, x, y, closeness), key=cut.file),
    ]
    return images, _pixel_advice(cut)


def _pixel_advice(cut: ClosePixels) -> str:
    across = f"The crop uses {cut.crop_width} real pixels across"
    if cut.fitted_crop_width is not None:
        across += f" the shop photo and {cut.fitted_crop_width} across the fitted background"
    advice = f"{across}. The clip is {PORTRAIT_CLIP_WIDTH} pixels wide."
    if cut.crop_width >= PORTRAIT_CLIP_WIDTH:
        return advice
    advice += (
        " The crop will stretch in the clip, so small print and fine detail may be soft "
        "at that end of the move."
    )
    closest = math.floor(cut.frame_width / PORTRAIT_CLIP_WIDTH * 100) / 100
    if closest < 1:
        return advice + " Even the whole picture is too narrow to stay sharp at the clip's width."
    return advice + f" The closest this picture stays sharp is {closest:g} times closer."


def _label(picture: ProducedItem, x: int, y: int, closeness: float) -> str:
    return f"Close frame of picture {picture.pk} at {x}%, {y}%, {closeness} times closer"


def shown_close_frame(
    call: ToolCall,
    run: SceneAgentRun,
    picture: ProducedItem,
    x: int,
    y: int,
    closeness: float,
) -> str | None:
    """The frame handed back before this turn, matching the picture and exact framing."""
    label = _label(picture, x, y, closeness)
    previews = (
        ToolCall.objects.filter(
            scene_run=run,
            tool=ShowCloseFrame.name,
            answer="made",
            finished_at__lte=call.created_at,
            pictures__contains=[{"label": label}],
        )
        .order_by("-finished_at", "-pk")
        .values_list("pictures", flat=True)
    )
    # A finished preview can be left out of the next model turn by the safety filter.
    turns = ModelCall.objects.filter(
        tool_call__scene_run=run,
        tool_call__tool=lifecycle.TURNS,
        outcome=ModelCall.Outcome.SUCCEEDED,
        images__contains=[{"label": label}],
        created_at__lte=call.created_at,
    ).values_list("images", flat=True)
    seen = {frame["key"] for images in turns for frame in images if frame["label"] == label}
    if not seen:
        return None
    return next(
        (
            str(frame["key"])
            for images in previews
            for frame in images
            if frame["label"] == label and frame["key"] in seen
        ),
        None,
    )


def _detail_source(
    scene: Scene, form: dict[str, object], photos: list[SelectedPhoto]
) -> real_photo.DetailSource | None:
    number = form.get("real_photo")
    if number is None:
        return None
    how, focus_x, focus_y = form.get("how"), form.get("focus_x"), form.get("focus_y")
    feather = form.get("feather_rows")
    source = next((photo for photo in photos if photo.library_number == number), None)
    reason = "the original photo or its framing is missing"
    if (
        source is not None
        and (how == "cropped" or how == "extended")
        and isinstance(focus_x, int)
        and isinstance(focus_y, int)
    ):
        try:
            return real_photo.detail_source(
                source.file,
                how,
                focus_x,
                focus_y,
                feather=feather if isinstance(feather, int) else None,
            )
        except real_photo.OriginalNotReadable as error:
            reason = str(error)
    notices.post_notice(
        scene.job,
        notices.REAL_PHOTO_DETAIL_FELL_BACK,
        f"Scene {scene.number}: cropped the fitted frame for the close view because "
        f"library item {number}'s full-size pixels couldn't be used ({reason}).",
        Message.Level.PROBLEM,
        scene=scene.number,
    )
    return None
