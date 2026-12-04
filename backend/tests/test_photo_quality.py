"""Check a photo's pixel note without reading a page or calling a model."""

import io

import numpy as np
import pytest
from PIL import Image, ImageDraw

from jobs.photo_quality import measure


def _png(image: Image.Image) -> bytes:
    encoded = io.BytesIO()
    image.save(encoded, "PNG")
    return encoded.getvalue()


def _detailed_photo(side: int) -> Image.Image:
    pixels = np.random.default_rng(7).integers(0, 256, size=(side, side), dtype=np.uint8)
    return Image.fromarray(pixels)


def test_pixel_notes_measure_detail_before_and_after_enlargement() -> None:
    picture = _detailed_photo(2000)
    enlarged = picture.resize((667, 667), Image.Resampling.LANCZOS).resize(
        picture.size, Image.Resampling.BICUBIC
    )

    original = measure(_png(picture))
    resized = measure(_png(enlarged))

    assert 1 <= original.enlargement <= 1.15
    assert original.note == "2000 x 2000 px"
    assert resized.enlargement >= 1.5
    assert resized.note == (
        f"2000 x 2000 px, real detail of about {round(2000 / resized.enlargement)} px"
    )


def test_flat_or_fully_transparent_pixels_have_no_measurable_enlargement() -> None:
    clear_texture = _detailed_photo(300).convert("RGBA")
    clear_texture.putalpha(0)
    for image in (Image.new("L", (300, 300), 70), clear_texture):
        measurement = measure(_png(image))
        assert measurement.enlargement == 1
        assert measurement.note == "300 x 300 px"


@pytest.mark.parametrize("transparent", [False, True])
def test_grayscale_png_depth_does_not_change_the_measurement(transparent: bool) -> None:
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

    assert standard.note == deep.note
    assert deep.enlargement == pytest.approx(standard.enlargement)
