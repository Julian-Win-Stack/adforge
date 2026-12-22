"""Measure how much of a shop photo's size comes from enlargement."""

import io
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageMath, ImageOps

from adforge import file_store
from chat.models import Message

from . import notices
from .models import Job

MAX_SIDE = 4000
FACTORS = (1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8)
SURVIVAL = 0.85
SHARP_FACTOR = 1.35
MEASURE_FAILURES = (OSError, ValueError, SyntaxError, Image.DecompressionBombError)


@dataclass(frozen=True)
class PhotoMeasure:
    width: int
    height: int
    measured_width: int
    measured_height: int
    enlargement: float

    @property
    def note(self) -> str:
        size = f"{self.width} x {self.height} px"
        if self.enlargement < 1.2:
            return size
        detail = round(max(self.measured_width, self.measured_height) / self.enlargement)
        return f"{size}, real detail of about {detail} px"


def measure(content: bytes) -> PhotoMeasure:
    """Measure what fraction of the original edges survives each resampling."""
    with Image.open(io.BytesIO(content)) as source:
        grey = _greyscale(ImageOps.exif_transpose(source))
    width, height = grey.size
    if (longest := max(width, height)) > MAX_SIDE:
        grey = grey.resize(_scaled_size(grey.size, MAX_SIDE / longest), Image.Resampling.LANCZOS)
    return PhotoMeasure(width, height, *grey.size, _enlargement(grey))


def _greyscale(picture: Image.Image) -> Image.Image:
    if picture.mode.startswith("I;16"):
        # Converting straight to L clips 16-bit levels above 255.
        levels = picture.convert("I")
        grey = levels.point(lambda level: level * (1 / 257) + 0.5).convert("L")
        if isinstance(transparent := picture.info.get("transparency"), int):
            alpha: Image.Image = ImageMath.lambda_eval(
                lambda values: (values["levels"] != transparent) * 255,
                levels=levels,
            )
            picture = Image.merge("RGBA", (grey, grey, grey, alpha.convert("L")))
        else:
            picture = grey
    if picture.has_transparency_data:
        matte = Image.new("RGBA", picture.size, "white")
        matte.alpha_composite(picture.convert("RGBA"))
        picture = matte
    return picture.convert("L")


def _scaled_size(size: tuple[int, int], scale: float) -> tuple[int, int]:
    width, height = size
    return max(1, round(width * scale)), max(1, round(height * scale))


def _enlargement(grey: Image.Image) -> float:
    pixels = np.asarray(grey)
    count = pixels.size // 50
    if count < 50 or pixels.min() == pixels.max():
        return 1
    strength = _gradient(pixels)
    indices = np.argpartition(strength.ravel(), -count)[-count:].copy()
    original = float(strength.ravel()[indices].mean())
    if original < 4:
        return 1
    y, x = np.divmod(indices, grey.width)
    del strength
    previous_k, previous_share = 1.0, 1.0
    for k in FACTORS:
        shrunk = grey.resize(_scaled_size(grey.size, 1 / k), Image.Resampling.LANCZOS)
        restored = np.asarray(shrunk.resize(grey.size, Image.Resampling.BICUBIC))
        share = _edge_strength(restored, y, x) / original
        if share < SURVIVAL:
            crossing = previous_k + (k - previous_k) * (
                (previous_share - SURVIVAL) / (previous_share - share)
            )
            return max(1, crossing / SHARP_FACTOR)
        previous_k, previous_share = k, share
    return FACTORS[-1] / SHARP_FACTOR


def _gradient(image: NDArray[np.uint8]) -> NDArray[np.float32]:
    pixels = image.astype(np.float32)
    height, width = pixels.shape
    dx: NDArray[np.float32] = np.gradient(pixels, axis=1) if width > 1 else np.zeros_like(pixels)
    dy = np.gradient(pixels, axis=0) if height > 1 else np.zeros_like(pixels)
    np.hypot(dx, dy, out=dx)
    return dx


def _edge_strength(pixels: NDArray[np.uint8], y: NDArray[np.intp], x: NDArray[np.intp]) -> float:
    """Central differences at the chosen edges, one-sided on the image boundary."""
    height, width = pixels.shape
    left, right = np.maximum(x - 1, 0), np.minimum(x + 1, width - 1)
    top, bottom = np.maximum(y - 1, 0), np.minimum(y + 1, height - 1)
    dx = (pixels[y, right].astype(np.float32) - pixels[y, left]) / np.maximum(right - left, 1)
    dy = (pixels[bottom, x].astype(np.float32) - pixels[top, x]) / np.maximum(bottom - top, 1)
    return float(np.hypot(dx, dy).mean())


def pixel_note(job: Job, file: str, content: bytes | None = None) -> str:
    """Give the file's pixel note, or keep its ordinary label when it cannot be measured."""
    measurement = measure_file(job, file, content)
    return "" if measurement is None else measurement.note


def quiet_pixel_note(content: bytes) -> str | None:
    """The photo's pixel note, or None when it can't be measured, with nothing told: then
    pixel_note says why."""
    try:
        return measure(content).note
    except MEASURE_FAILURES:
        return None


def measure_file(job: Job, file: str, content: bytes | None = None) -> PhotoMeasure | None:
    try:
        return measure(file_store.read(file) if content is None else content)
    except MEASURE_FAILURES as error:
        notices.post_notice(
            job,
            notices.PHOTO_NOT_MEASURED,
            f"Product photo {file} could not be measured ({error}).",
            Message.Level.PROBLEM,
        )
        return None
