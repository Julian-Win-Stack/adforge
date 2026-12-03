"""A planned still shot pins one end to the starting picture and the other to a crop."""

import io
from dataclasses import dataclass

import PIL.Image

from adforge import file_store
from agents.scene_prompts import NOT_STILL, PULL_BACK, PUSH_IN, StillShot
from jobs import real_photo

__all__ = ["NOT_STILL", "PULL_BACK", "PUSH_IN", "StillShot", "crop", "frames"]

_SAVED_DIRECTIONS = {"where it fits: pull back": PULL_BACK, "how it looks: push in": PUSH_IN}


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
    frame_width: int
    fitted_crop_width: int | None = None


def crop_with_pixels(
    key: str,
    centre_x: int,
    centre_y: int,
    *,
    closeness: float,
    source: real_photo.DetailSource | None = None,
) -> ClosePixels:
    """Keep the exact crop and how many pixels it uses before being scaled back up."""
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        picture = opened.convert("RGB")
    box = crop_box(picture.size, centre_x, centre_y, closeness)
    left, top, right, bottom = box
    crop_width, frame_width = right - left, picture.width
    fitted_crop_width = None
    cut = picture.crop(box).resize(picture.size, PIL.Image.Resampling.LANCZOS)
    if source is not None and (details := real_photo.detail_crop(box, source)) is not None:
        cut = real_photo.sharpen_detail(cut, box, source)
        if (details.top, details.bottom) != (top, bottom):
            fitted_crop_width = crop_width
        source_left, _, source_right, _ = details.original_box
        crop_width, frame_width = source_right - source_left, details.frame_width
    out = io.BytesIO()
    cut.save(out, format="PNG")
    return ClosePixels(
        file_store.save("still_shot_crop.png", out.getvalue()),
        crop_width,
        frame_width,
        fitted_crop_width,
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
