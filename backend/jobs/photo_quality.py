"""Pixel measurements for the notes under kept product photos."""

import io
from dataclasses import dataclass

from PIL import Image, ImageFilter, ImageMath, ImageStat

from adforge import file_store
from chat.models import Message

from . import notices
from .models import Job

SAMPLE_SIDE = 256
# Keep the sharp label for normal shop photos with little texture. The public photo audit
# found a minimum of 37 units, including the examples that worked with a close crop.
SHARP_AT = 16.0
LAPLACIAN = ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=1, offset=128)


@dataclass(frozen=True)
class PhotoMeasure:
    width: int
    height: int
    sharpness: float

    @property
    def note(self) -> str:
        sharp_or_soft = "sharp" if self.sharpness >= SHARP_AT else "soft"
        return f"{self.width} x {self.height} px, {sharp_or_soft}"


def measure(content: bytes) -> PhotoMeasure:
    """Measure the stored pixels and the spread of a size-normalized greyscale Laplacian."""
    with Image.open(io.BytesIO(content)) as source:
        picture: Image.Image = source
        width, height = picture.size
        longest = max(width, height)
        size = (
            max(3, round(width * SAMPLE_SIDE / longest)),
            max(3, round(height * SAMPLE_SIDE / longest)),
        )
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
            sample = picture.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
            grey = Image.alpha_composite(Image.new("RGBA", size, "white"), sample).convert("L")
        else:
            grey = picture.convert("L").resize(size, Image.Resampling.LANCZOS)
        # Pillow leaves the outer pixel border unchanged when applying the 3x3 kernel.
        edges = grey.filter(LAPLACIAN).crop((1, 1, grey.width - 1, grey.height - 1))
        return PhotoMeasure(width, height, float(ImageStat.Stat(edges).var[0]))


def pixel_note(job: Job, file: str, content: bytes | None = None) -> str:
    """Give the file's pixel note, or keep its ordinary label when it cannot be measured."""
    try:
        return measure(file_store.read(file) if content is None else content).note
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        notices.post_notice(
            job,
            notices.PHOTO_NOT_MEASURED,
            f"Product photo {file} could not be measured ({error}). "
            "It was kept without a pixel note.",
            Message.Level.PROBLEM,
        )
        return ""
