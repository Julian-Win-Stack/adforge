"""Check a photo's pixel note without reading a page or calling a model."""

import io

import pytest
from PIL import Image, ImageDraw, ImageFilter

from jobs.photo_quality import measure


def _png(image: Image.Image) -> bytes:
    encoded = io.BytesIO()
    image.save(encoded, "PNG")
    return encoded.getvalue()


def test_the_sharp_and_soft_notes_are_stable_at_half_size() -> None:
    sharp = Image.new("L", (512, 512), 238)
    draw = ImageDraw.Draw(sharp)
    for x in range(70, 440, 55):
        for y in range(70, 440, 55):
            draw.rectangle((x, y, x + 24, y + 25), fill=12)
    soft = sharp.filter(ImageFilter.GaussianBlur(12))

    for image, expected in ((sharp, "sharp"), (soft, "soft")):
        original = measure(_png(image))
        assert original.note == f"512 x 512 px, {expected}"

        half = measure(_png(image.resize((256, 256), Image.Resampling.LANCZOS)))
        assert half.note == f"256 x 256 px, {expected}"
        assert half.sharpness == pytest.approx(original.sharpness, abs=0.01)


@pytest.mark.parametrize("transparent", [False, True])
def test_grayscale_png_depth_does_not_change_the_sharpness(transparent: bool) -> None:
    eight_bit = Image.new("L", (256, 256), 140)
    draw = ImageDraw.Draw(eight_bit)
    draw.rectangle((28, 32, 200, 210), fill=230)
    draw.rectangle((60, 60, 192, 175), fill=50)
    # Every 8-bit level n corresponds to n * 257 in a 16-bit image, or two bytes of n.
    samples = bytes(byte for level in eight_bit.tobytes() for byte in (level, level))
    sixteen_bit = Image.frombytes("I;16", eight_bit.size, samples)
    if transparent:
        eight_bit.info["transparency"] = 140
        sixteen_bit.info["transparency"] = 140 * 257

    standard = measure(_png(eight_bit))
    deep = measure(_png(sixteen_bit))

    assert standard.note == deep.note == "256 x 256 px, sharp"
    assert deep.sharpness == pytest.approx(standard.sharpness, abs=0.01)
