"""Preview the exact free crop a pinned product shot will use."""

from dataclasses import dataclass
from typing import ClassVar

from pydantic import Field

from agents.loop import Tool
from agents.models import ToolCall
from agents.shop_photo_detail import MIN_REAL_PIXELS
from chat.models import Message
from gateway.creatify_adapter import PORTRAIT_CLIP_WIDTH
from gateway.models import ModelCall
from gateway.types import Image
from jobs import notices, real_photo, sharpen
from jobs.models import ProducedItem, Scene, SceneAgentRun

from . import lifecycle
from .photos import SelectedPhoto, evidence_photos
from .still_shot import (
    MAX_CLOSENESS,
    MIN_CLOSENESS,
    ClosePixels,
    crop_with_pixels,
    photo_width,
)


class ShowCloseFrame(Tool):
    """Show the exact close frame for a pinned product zoom without a paid call. Look at
    the whole product and the crop before using the same picture, centre and closeness in
    film_silent. Preview again if any of them change."""

    name: ClassVar[str] = "show_close_frame"
    picture: int | None = Field(
        default=None, description="Starting picture ID; omit for the current working picture."
    )
    crop_x: int = Field(default=50, description="Crop centre from the left, in % (0-100).")
    crop_y: int = Field(default=50, description="Crop centre from the top, in % (0-100).")
    closeness: float = Field(
        allow_inf_nan=False,
        description=f"How many times closer than the whole frame, {MIN_CLOSENESS:g} to "
        f"{MAX_CLOSENESS:g}.",
    )
    sharpen: bool = Field(
        default=True,
        description="Sharpen a small shop photo for this close frame, as in use_shop_photo's "
        "sharpen choice. Off cuts the frame from the photo's own pixels as they are.",
    )

    def clamped(self) -> tuple[int, int, float, str]:
        """The crop centre and closeness moved into range, and what code changed."""
        x, y = min(max(self.crop_x, 0), 100), min(max(self.crop_y, 0), 100)
        closeness = min(max(self.closeness, MIN_CLOSENESS), MAX_CLOSENESS)
        if (x, y, closeness) == (self.crop_x, self.crop_y, self.closeness):
            return x, y, closeness, ""
        return (
            x,
            y,
            closeness,
            f"Code set the crop centre to {x}%, {y}% and the closeness to {closeness:g}.",
        )


def _closest_keeping(
    key: str, x: int, y: int, closeness: float, source: real_photo.DetailSource
) -> float | None:
    """The closest closeness, from `closeness` down to the least, whose crop keeps at least
    `MIN_REAL_PIXELS` of the shop photo's own pixels across; None when none does."""
    for hundredths in range(round(closeness * 100), round(MIN_CLOSENESS * 100) - 1, -1):
        candidate = hundredths / 100
        own = photo_width(key, x, y, candidate, source)
        if own is None or own >= MIN_REAL_PIXELS:
            return candidate
    return None


def close_frame_images(
    scene: Scene,
    picture: ProducedItem,
    x: int,
    y: int,
    closeness: float,
    *,
    sharpen: bool = True,
) -> tuple[list[Image], str]:
    form = (picture.sent or {}).get("form") or {}
    if form.get("how") == "new_place":
        return _new_place_close_frame(picture, form, x, y, closeness)
    photo = _shop_photo(scene, form, evidence_photos(picture))
    source = None if photo is None else photo.source
    sharpened_from = None
    lowered = ""
    if photo is not None:
        own = photo_width(picture.file, x, y, closeness, photo.source)
        if own is not None and own < MIN_REAL_PIXELS:
            closest = _closest_keeping(picture.file, x, y, closeness, photo.source)
            if closest is None:
                least = photo_width(picture.file, x, y, MIN_CLOSENESS, photo.source)
                return [Image(label=f"Whole starting picture {picture.pk}", key=picture.file)], (
                    f"No close frame: library photo {photo.number} can't go closer at its "
                    f"resolution. Even {MIN_CLOSENESS:g} times closer keeps {least} of its own "
                    f"pixels across, under the {MIN_REAL_PIXELS} line. Film this shot from the "
                    "starting picture alone."
                )
            lowered = (
                f" Code lowered the closeness from {closeness:g} to {closest:g}, the closest "
                f"that keeps {MIN_REAL_PIXELS} of library photo {photo.number}'s own pixels "
                "across. Use this frame's number in film."
            )
            closeness = closest
            own = photo_width(picture.file, x, y, closeness, photo.source)
        if sharpen and own is not None and own < PORTRAIT_CLIP_WIDTH:
            sharper = _sharpened(scene, photo)
            if sharper is not None:
                source, sharpened_from = sharper, own
    cut = crop_with_pixels(
        picture.file, x, y, closeness=closeness, source=source, minimum_width=PORTRAIT_CLIP_WIDTH
    )
    images = [
        Image(label=f"Whole starting picture {picture.pk}", key=picture.file),
        Image(label=_label(picture, x, y, closeness), key=cut.file),
    ]
    return images, _pixel_advice(cut, sharpened_from) + lowered


def _pixel_advice(cut: ClosePixels, sharpened_from: int | None) -> str:
    """What the crop's pixels mean for the clip. `sharpened_from` is the shop photo's own
    pixels across the crop when code cut it from the photo's sharpened copy instead."""
    own = cut.crop_width if sharpened_from is None else sharpened_from
    across = f"The crop uses {own} real pixels across"
    if cut.fitted_crop_width is not None:
        across += f" the shop photo and {cut.fitted_crop_width} across the fitted background"
    advice = f"{across}."
    if sharpened_from is not None:
        advice += (
            " Code sharpened this shop photo for this close frame, so the crop now holds "
            f"{cut.crop_width} pixels across. Sharpening can make the product lose some of its "
            "details."
        )
    advice += f" The clip is {PORTRAIT_CLIP_WIDTH} pixels wide."
    main_stretches = cut.crop_width < PORTRAIT_CLIP_WIDTH
    background_stretches = (
        cut.fitted_crop_width is not None and cut.fitted_crop_width < PORTRAIT_CLIP_WIDTH
    )
    if not (main_stretches or background_stretches):
        return advice
    if background_stretches and not main_stretches:
        advice += " The fitted background will stretch in the clip. The shop photo stays sharp."
    else:
        subject = (
            "The shop photo"
            if cut.fitted_crop_width is not None and not background_stretches
            else "The crop"
        )
        advice += (
            f" {subject} will stretch in the clip, so small print and fine detail may be soft "
            "at that end of the move."
        )
    closest = cut.sharp_closeness
    if closest is None:
        return advice + " Even the whole picture is too narrow to stay sharp at the clip's width."
    limit = f" The closest this picture stays sharp is {closest:g} times closer"
    if closest < MIN_CLOSENESS:
        limit += ", below the available crop range"
    return advice + limit + "."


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


@dataclass(frozen=True)
class _ShopPhoto:
    """The shop photo a starting picture was fitted from, and how it was placed."""

    number: object
    key: str
    how: real_photo.FitMethod
    focus_x: int
    focus_y: int
    feather: int | None
    source: real_photo.DetailSource


def _shop_photo(
    scene: Scene, form: dict[str, object], photos: list[SelectedPhoto]
) -> _ShopPhoto | None:
    number = form.get("real_photo")
    if number is None:
        return None
    how, focus_x, focus_y = form.get("how"), form.get("focus_x"), form.get("focus_y")
    feather = form.get("feather_rows")
    feather = feather if isinstance(feather, int) else None
    photo = next((photo for photo in photos if photo.library_number == number), None)
    reason = "the original photo or its framing is missing"
    if (
        photo is not None
        and (how == "cropped" or how == "extended")
        and isinstance(focus_x, int)
        and isinstance(focus_y, int)
    ):
        try:
            source = real_photo.detail_source(photo.file, how, focus_x, focus_y, feather=feather)
        except real_photo.OriginalNotReadable as error:
            reason = str(error)
        else:
            return _ShopPhoto(number, photo.file, how, focus_x, focus_y, feather, source)
    notices.post_notice(
        scene.job,
        notices.REAL_PHOTO_DETAIL_FELL_BACK,
        f"Scene {scene.number}: cropped the fitted frame for the close view because "
        f"library item {number}'s full-size pixels couldn't be used ({reason}).",
        Message.Level.PROBLEM,
        scene=scene.number,
    )
    return None


def _sharpened(scene: Scene, photo: _ShopPhoto) -> real_photo.DetailSource | None:
    """The shop photo's copy enlarged twice by the sharpening model, placed as the photo was;
    None, with a notice, when it can't be made."""
    try:
        return real_photo.detail_source(
            sharpen.doubled(photo.key),
            photo.how,
            photo.focus_x,
            photo.focus_y,
            feather=photo.feather,
        )
    except (sharpen.SharpeningFailed, real_photo.OriginalNotReadable) as error:
        reason = str(error)
    notices.post_notice(
        scene.job,
        notices.CLOSE_FRAME_NOT_SHARPENED,
        f"Scene {scene.number}: cut the close frame from library item {photo.number}'s own "
        f"pixels because the photo couldn't be sharpened ({reason}).",
        Message.Level.PROBLEM,
        scene=scene.number,
    )
    return None


def _new_place_close_frame(
    picture: ProducedItem, form: dict[str, object], x: int, y: int, closeness: float
) -> tuple[list[Image], str]:
    """A plain crop of a new-place picture (prototype #1500), so the drawn place stays. The
    photo's own pixels across the crop are counted from its recorded placement."""
    own_whole = form.get("own_pixels")
    number = form.get("real_photo")
    whole = [Image(label=f"Whole starting picture {picture.pk}", key=picture.file)]
    lowered = ""
    if isinstance(own_whole, int) and own_whole > 0:
        if own_whole / MIN_CLOSENESS < MIN_REAL_PIXELS:
            return whole, (
                f"No close frame: library photo {number} can't go closer at its resolution. "
                f"Even {MIN_CLOSENESS:g} times closer keeps {round(own_whole / MIN_CLOSENESS)} "
                f"of its own pixels across, under the {MIN_REAL_PIXELS} line. Film this shot "
                "from the starting picture alone."
            )
        closest = max(MIN_CLOSENESS, int(own_whole / MIN_REAL_PIXELS * 100) / 100)
        if closeness > closest:
            lowered = (
                f" Code lowered the closeness from {closeness:g} to {closest:g}, the closest "
                f"that keeps {MIN_REAL_PIXELS} of library photo {number}'s own pixels across. "
                "Use this frame's number in film."
            )
            closeness = closest
    cut = crop_with_pixels(picture.file, x, y, closeness=closeness)
    images = [*whole, Image(label=_label(picture, x, y, closeness), key=cut.file)]
    if isinstance(own_whole, int) and own_whole > 0:
        own = round(own_whole / closeness)
        advice = (
            f"The crop holds {own} of library photo {number}'s own pixels across. The clip is "
            f"{PORTRAIT_CLIP_WIDTH} pixels wide."
        )
        if own < PORTRAIT_CLIP_WIDTH:
            advice += " Small print and fine detail may be soft at that end of the move."
    else:
        advice = _pixel_advice(cut, None)
    return images, advice + lowered
