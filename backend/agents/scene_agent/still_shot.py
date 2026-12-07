"""A planned still shot pins one end to the starting picture and the other to a crop."""

import io
from dataclasses import dataclass

import PIL.Image

from adforge import file_store
from agents.scene_prompts import NOT_STILL, PULL_BACK, PUSH_IN, StillShot
from jobs import real_photo

__all__ = ["NOT_STILL", "PULL_BACK", "PUSH_IN", "StillShot", "crop", "frames"]

_SAVED_DIRECTIONS = {"where it fits: pull back": PULL_BACK, "how it looks: push in": PUSH_IN}
MIN_CLOSENESS = 1.5
MAX_CLOSENESS = 2.5


def normalize_direction(value: object) -> object:
    """Accept the direction labels already stored in earlier film calls."""
    return _SAVED_DIRECTIONS.get(value, value) if isinstance(value, str) else value


def _start(size: int, kept: int, centre: int) -> int:
    """Where a span of `kept` pixels centred at `centre` percent of `size` starts, kept
    inside the picture."""
    start = round(size * min(max(centre, 0), 100) / 100 - kept / 2)
    return min(max(start, 0), size - kept)


def crop_box(
    size: tuple[int, int], centre_x: int, centre_y: int, closeness: float
) -> tuple[int, int, int, int]:
    width, height = size
    kept_width = max(1, round(width / closeness))
    kept_height = max(1, round(height / closeness))
    left = _start(width, kept_width, centre_x)
    top = _start(height, kept_height, centre_y)
    return left, top, left + kept_width, top + kept_height


def crop(
    key: str,
    centre_x: int,
    centre_y: int,
    *,
    closeness: float = 2.5,
    source: real_photo.DetailSource | None = None,
) -> str:
    """A crop of the picture `key` around `centre_x`, `centre_y` (percent of its width from
    the left and of its height from the top), kept inside the picture and scaled back to its
    size. Returns the crop's key."""
    return crop_with_pixels(key, centre_x, centre_y, closeness=closeness, source=source).file


@dataclass(frozen=True)
class ClosePixels:
    file: str
    crop_width: int
    fitted_crop_width: int | None = None
    sharp_closeness: float | None = None


def _pixel_widths(
    box: real_photo.Box, detail: real_photo.DetailCrop | None
) -> tuple[int, int | None]:
    left, top, right, bottom = box
    fitted_width = right - left
    if detail is None:
        return fitted_width, None
    source_left, _, source_right, _ = detail.original_box
    drawn = fitted_width if (detail.top, detail.bottom) != (top, bottom) else None
    return source_right - source_left, drawn


def _sharp_closeness(
    size: tuple[int, int],
    centre_x: int,
    centre_y: int,
    source: real_photo.DetailSource | None,
    minimum_width: int,
) -> float | None:
    # A change in closeness can move a crop across a fitted band's seam or round an original
    # pixel out of one edge. Test each hundredth we could report using the same crop geometry.
    for hundredths in range(round(MAX_CLOSENESS * 100), 99, -1):
        candidate = hundredths / 100
        box = crop_box(size, centre_x, centre_y, candidate)
        detail = real_photo.detail_crop(box, source) if source is not None else None
        primary, fitted = _pixel_widths(box, detail)
        if primary >= minimum_width and (fitted is None or fitted >= minimum_width):
            return candidate
    return None


def photo_width(
    key: str, centre_x: int, centre_y: int, closeness: float, source: real_photo.DetailSource
) -> int | None:
    """How many of `source`'s own pixels across the crop of the picture `key` holds, or None
    when the crop holds none of them (it lies in a drawn band)."""
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        size = opened.size
    detail = real_photo.detail_crop(crop_box(size, centre_x, centre_y, closeness), source)
    if detail is None:
        return None
    left, _, right, _ = detail.original_box
    return right - left


def crop_with_pixels(
    key: str,
    centre_x: int,
    centre_y: int,
    *,
    closeness: float,
    source: real_photo.DetailSource | None = None,
    minimum_width: int = 0,
) -> ClosePixels:
    """Keep the exact crop and how many pixels it uses before being scaled back up."""
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        picture = opened.convert("RGB")
    box = crop_box(picture.size, centre_x, centre_y, closeness)
    detail = real_photo.detail_crop(box, source) if source is not None else None
    crop_width, fitted_crop_width = _pixel_widths(box, detail)
    cut = picture.crop(box).resize(picture.size, PIL.Image.Resampling.LANCZOS)
    if source is not None and detail is not None:
        cut = real_photo.sharpen_detail(cut, box, source)
    out = io.BytesIO()
    cut.save(out, format="PNG")
    sharp_closeness = (
        _sharp_closeness(picture.size, centre_x, centre_y, source, minimum_width)
        if min(crop_width, fitted_crop_width or crop_width) < minimum_width
        else None
    )
    return ClosePixels(
        file_store.save("still_shot_crop.png", out.getvalue()),
        crop_width,
        fitted_crop_width,
        sharp_closeness,
    )


def frames(
    picture: str,
    shot: StillShot,
    centre_x: int,
    centre_y: int,
    *,
    source: real_photo.DetailSource | None = None,
) -> tuple[str, str]:
    """The clip's first and last frames for a still shot of `picture`: a pull back starts on
    the crop and ends on the whole picture; a push in is the other way round."""
    assert shot != NOT_STILL
    cut = crop(picture, centre_x, centre_y, source=source)
    return (cut, picture) if shot == PULL_BACK else (picture, cut)
