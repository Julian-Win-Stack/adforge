"""Preview the exact free crop a pinned product shot will use."""

import io
import math
from dataclasses import dataclass, replace
from typing import ClassVar

import numpy as np
import PIL.Image
from pydantic import Field

from adforge import file_store
from agents.loop import Tool
from agents.models import ToolCall
from agents.shop_photo_detail import MIN_REAL_PIXELS
from chat.models import Message
from gateway.creatify_adapter import PORTRAIT_CLIP_WIDTH
from gateway.models import ModelCall
from gateway.types import Image
from jobs import draw_around, new_place, notices, photo_quality, real_photo, sharpen
from jobs.models import ProducedItem, Scene, SceneAgentRun

from . import lifecycle, new_place_photo, real_product_again
from .photos import SelectedPhoto, evidence_photos
from .silent import LOSES_DETAIL, SHARPEN_CHOICE
from .still_shot import (
    MAX_CLOSENESS,
    MIN_CLOSENESS,
    ClosePixels,
    crop_box,
    crop_with_pixels,
    photo_width,
)

NO_CLOSE_FRAME_PUSH_IN = (
    "A push in can still be filmed without a close frame number: film with move push in and "
    "no close_frame, and the clip is a small, slow push in on the starting picture with no "
    "last frame."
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
    sharpen: bool | None = Field(
        default=None,
        description=f"{SHARPEN_CHOICE} Left out, the close frame follows the starting "
        "picture's own fit: on, unless use_shop_photo turned sharpening off.",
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


@dataclass(frozen=True)
class CloseFrame:
    """The pictures to show, what the crop's pixels mean for the clip, and whether a close
    frame is among the pictures (none when even the least closeness is under the line)."""

    images: list[Image]
    advice: str
    has_close_frame: bool = True


def close_frame_images(
    scene: Scene,
    picture: ProducedItem,
    x: int,
    y: int,
    closeness: float,
    *,
    sharpen: bool | None = None,
) -> CloseFrame:
    """The whole picture and its close frame, with what the crop's pixels mean for the clip.
    A crop that would hold fewer than `MIN_REAL_PIXELS` of the shop photo's own pixels across
    (counted as the detail check counts them) is taken at the closest closeness that keeps
    them; when none does, only the whole picture comes back, with the reason. `sharpen` left
    out follows the starting picture's fit."""
    whole = Image(label=f"Whole starting picture {picture.pk}", key=picture.file)
    form = (picture.sent or {}).get("form") or {}
    # A pasted picture, or an edit of a fitted shop photo that got the real product pasted
    # again, is cut plainly and pasted again (spec #1640 part 8.5).
    if form.get("how") == new_place_photo.HOW or new_place_photo.holds_paste(picture):
        return _new_place_close_frame(picture, form, whole, x, y, closeness)
    if sharpen is None:
        sharpen = form.get("sharpen") is not False
    plain = form.get("plain_sharpen") is True
    photo = _shop_photo(scene, form, evidence_photos(picture))
    source = None if photo is None else photo.source
    sharpened_from = None
    lowered = ""
    if photo is not None:
        asked = closeness
        measurement = photo_quality.measure_file(scene.job, photo.key)
        enlargement = 1.0 if measurement is None else measurement.enlargement
        closest = _closest_keeping_own_pixels(
            picture.file, x, y, closeness, photo.source, enlargement
        )
        if closest is None:
            least = photo_width(picture.file, x, y, MIN_CLOSENESS, photo.source) or 0
            return CloseFrame(
                [whole],
                f"No close frame: even {MIN_CLOSENESS:g} times closer keeps "
                f"{round(least / enlargement)} of library photo {photo.number}'s own pixels "
                f"across, under the {MIN_REAL_PIXELS} line. Film this shot from the starting "
                f"picture alone. {NO_CLOSE_FRAME_PUSH_IN}",
                has_close_frame=False,
            )
        if closest < asked:
            closeness = closest
            lowered = (
                f" Code lowered the closeness from {asked:g} to {closest:g}, the closest that "
                f"keeps {MIN_REAL_PIXELS} of library photo {photo.number}'s own pixels across. "
                "Use this frame's number in film."
            )
        own = photo_width(picture.file, x, y, closeness, photo.source)
        if sharpen and own is not None and own < PORTRAIT_CLIP_WIDTH:
            sharper = _sharpened(scene, photo, plain=plain)
            if sharper is not None:
                source, sharpened_from = sharper, own
    cut = crop_with_pixels(
        picture.file, x, y, closeness=closeness, source=source, minimum_width=PORTRAIT_CLIP_WIDTH
    )
    images = [whole, Image(label=_label(picture, x, y, closeness), key=cut.file)]
    return CloseFrame(images, _pixel_advice(cut, sharpened_from, plain=plain) + lowered)


def _new_place_close_frame(
    picture: ProducedItem,
    form: dict[str, object],
    whole: Image,
    x: int,
    y: int,
    closeness: float,
) -> CloseFrame:
    """A plain crop of a new-place picture, so the drawn place stays in it; it is not cut
    again from the shop photo and not sharpened again. The photo's own pixels across the crop
    are its own pixels across the frame, as the picture's form saved them, divided by the
    closeness, and kept at `MIN_REAL_PIXELS` or more."""
    own = form.get("own_pixels")
    number = form.get("real_photo")
    lowered = ""
    if isinstance(own, int) and own > 0:
        if own / MIN_CLOSENESS < MIN_REAL_PIXELS:
            return CloseFrame(
                [whole],
                f"No close frame: even {MIN_CLOSENESS:g} times closer keeps "
                f"{round(own / MIN_CLOSENESS)} of library photo {number}'s own pixels across, "
                f"under the {MIN_REAL_PIXELS} line. Film this shot from the starting picture "
                f"alone. {NO_CLOSE_FRAME_PUSH_IN}",
                has_close_frame=False,
            )
        closest = math.floor(own * 100 / MIN_REAL_PIXELS) / 100
        if closeness > closest:
            lowered = (
                f" Code lowered the closeness from {closeness:g} to {closest:g}, the closest "
                f"that keeps {MIN_REAL_PIXELS} of library photo {number}'s own pixels across. "
                "Use this frame's number in film."
            )
            closeness = closest
    cut = _pasted_again(
        picture,
        form,
        x,
        y,
        closeness,
        crop_with_pixels(
            picture.file, x, y, closeness=closeness, minimum_width=PORTRAIT_CLIP_WIDTH
        ),
    )
    images = [whole, Image(label=_label(picture, x, y, closeness), key=cut.file)]
    if not (isinstance(own, int) and own > 0):
        return CloseFrame(images, _pixel_advice(cut, None))
    across = round(own / closeness)
    advice = (
        f"The crop holds {across} of library photo {number}'s own pixels across. The clip is "
        f"{PORTRAIT_CLIP_WIDTH} pixels wide."
    )
    if across < PORTRAIT_CLIP_WIDTH:
        advice += " Small print and fine detail may be soft at that end of the move."
    return CloseFrame(images, advice + lowered)


def _pasted_again(
    picture: ProducedItem,
    form: dict[str, object],
    x: int,
    y: int,
    closeness: float,
    cut: ClosePixels,
) -> ClosePixels:
    """The crop of a picture holding the pasted real product, with the real product pasted
    again over it at the crop's larger size from the photo's own pixels, so it is not an
    enlarged, blurred copy (spec #1640 part 8.5). The place is known exactly, so there is no
    finder, size step or relight. The crop as it is when the picture holds no paste or a file
    can't be opened."""
    if not new_place_photo.holds_paste(picture):
        return cut
    with PIL.Image.open(io.BytesIO(file_store.read(picture.file))) as opened:
        size = opened.size
    left, top, right, bottom = crop_box(size, x, y, closeness)
    across, down = size[0] / (right - left), size[1] / (bottom - top)
    to_cut = np.asarray(
        [[across, 0, -left * across], [0, down, -top * down], [0, 0, 1]], np.float32
    )
    laid = np.vstack([np.asarray(form["matrix"], np.float32), [0, 0, 1]])
    again = new_place.paste_again(
        str(form["pasted_photo"]),
        str(form["body_mask"]),
        cut.file,
        (to_cut @ laid)[:2].astype(np.float32),
        name="close-frame-real.png",
    )
    if again is None:
        real_product_again.not_pasted(picture, "the close frame", "a file could not be opened")
        return cut
    return replace(cut, file=again[0])


def _closest_keeping_own_pixels(
    key: str,
    x: int,
    y: int,
    closeness: float,
    source: real_photo.DetailSource,
    enlargement: float,
) -> float | None:
    """The closest closeness, from `closeness` down to the least in hundredths, whose crop
    keeps `MIN_REAL_PIXELS` of the shop photo's own pixels across, its pixels divided by the
    photo's measured enlargement (a crop that holds none of them, lying in a drawn band, has
    nothing to keep); None when none does."""
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        size = opened.size
    for hundredths in range(round(closeness * 100), round(MIN_CLOSENESS * 100) - 1, -1):
        candidate = hundredths / 100
        detail = real_photo.detail_crop(crop_box(size, x, y, candidate), source)
        if detail is None:
            return candidate
        left, _, right, _ = detail.original_box
        if (right - left) / enlargement >= MIN_REAL_PIXELS:
            return candidate
    return None


def _pixel_advice(cut: ClosePixels, sharpened_from: int | None, *, plain: bool = False) -> str:
    """What the crop's pixels mean for the clip. `sharpened_from` is the shop photo's own
    pixels across the crop when code cut it from the photo's sharpened copy instead."""
    own = cut.crop_width if sharpened_from is None else sharpened_from
    across = f"The crop uses {own} real pixels across"
    if cut.fitted_crop_width is not None:
        across += f" the shop photo and {cut.fitted_crop_width} across the fitted background"
    advice = f"{across}."
    if sharpened_from is not None:
        if plain:
            advice += (
                f" The crop now holds {cut.crop_width} pixels across. {sharpen.PLAIN_SHARPENED}"
            )
        else:
            advice += (
                " Code sharpened this shop photo for this close frame, so the crop now holds "
                f"{cut.crop_width} pixels across. {LOSES_DETAIL}"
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
    if (
        number is None
        or form.get("how") == draw_around.HOW
        or form.get("polished_from") is not None
    ):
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


def _sharpened(
    scene: Scene, photo: _ShopPhoto, *, plain: bool = False
) -> real_photo.DetailSource | None:
    """Place the doubled copy as the photo was. Give a notice when it can't be made."""
    try:
        return real_photo.detail_source(
            sharpen.doubled(photo.key, plain=plain),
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
