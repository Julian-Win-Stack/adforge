"""Check a photo's pixel note without reading a page or calling a model."""

import io

from PIL import Image, ImageDraw, ImageFilter

from jobs.photo_quality import measure


def test_the_sharp_and_soft_notes_are_stable_at_half_size() -> None:
    sharp = Image.new("L", (512, 512), 238)
    draw = ImageDraw.Draw(sharp)
    for x in range(70, 440, 55):
        for y in range(70, 440, 55):
            draw.rectangle((x, y, x + 24, y + 25), fill=12)
    soft = sharp.filter(ImageFilter.GaussianBlur(12))

    for image, expected in ((sharp, "sharp"), (soft, "soft")):
        original = io.BytesIO()
        image.save(original, "PNG")
        assert measure(original.getvalue()).note == f"512 x 512 px, {expected}"

        half = io.BytesIO()
        image.resize((256, 256), Image.Resampling.LANCZOS).save(half, "PNG")
        assert measure(half.getvalue()).note == f"256 x 256 px, {expected}"
