"""A still shot's crop stays inside its starting picture, even centred on an edge."""

import io

import PIL.Image
import pytest

from adforge import file_store
from agents.scene_agent.still_shot import crop, crop_with_pixels, photo_width
from jobs import real_photo

from .conftest import picture

SIZE = 300


def _gradient() -> str:
    """A picture whose red grows left to right and green top to bottom."""
    image = PIL.Image.new("RGB", (SIZE, SIZE))
    image.putdata(
        [
            (x * 255 // (SIZE - 1), y * 255 // (SIZE - 1), 0)
            for y in range(SIZE)
            for x in range(SIZE)
        ]
    )
    out = io.BytesIO()
    image.save(out, format="PNG")
    return file_store.save("gradient.png", out.getvalue())


def _opened(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return opened.convert("RGB")


@pytest.mark.parametrize(
    ("centre_x", "centre_y", "top_left", "bottom_right"),
    [
        (50, 50, (76, 76), (178, 178)),  # x and y both cover pixels 90 through 209.
        (0, 0, (0, 0), (101, 101)),  # x and y both cover pixels 0 through 119.
        (100, 100, (153, 153), (255, 255)),  # x and y both cover pixels 180 through 299.
        (0, 50, (0, 76), (101, 178)),  # Clamp x on the left edge without shifting y.
    ],
    ids=["centre", "top-left", "bottom-right", "left-edge"],
)
def test_a_crop_keeps_two_fifths_of_each_side_inside_the_picture(
    centre_x: int, centre_y: int, top_left: tuple[int, int], bottom_right: tuple[int, int]
) -> None:
    cut = _opened(crop(_gradient(), centre_x, centre_y))

    assert cut.size == (SIZE, SIZE)
    for (x, y), (red, green) in [((0, 0), top_left), ((SIZE - 1, SIZE - 1), bottom_right)]:
        got = cut.getpixel((x, y))
        assert isinstance(got, tuple)
        assert abs(got[0] - red) <= 6 and abs(got[1] - green) <= 6, (x, y, got)


def test_the_reported_sharp_limit_uses_the_original_crops_rounded_edges() -> None:
    original = file_store.save("photo.png", picture(1183, 1900, (40, 60, 90)))
    fitted = file_store.save("extended.png", picture(1080, 1920, (40, 60, 90)))
    source = real_photo.detail_source(original, "extended", 50, 50)

    stretched = crop_with_pixels(fitted, 33, 50, closeness=1.54, source=source, minimum_width=768)

    assert stretched.crop_width == 767
    assert stretched.sharp_closeness == 1.53
    sharp = crop_with_pixels(fitted, 33, 50, closeness=stretched.sharp_closeness, source=source)
    assert sharp.crop_width >= 768


@pytest.mark.parametrize(
    ("how", "photo_size", "own_width"),
    [
        # A square photo shown 1080 wide between drawn bands: half of 1080 is 448 of its 896.
        ("extended", (896, 896), 448),
        # A tall photo cut to the frame's shape: half of the frame is 252 of its 504 columns.
        ("cropped", (504, 896), 252),
    ],
)
def test_a_photo_smaller_than_the_frame_is_counted_in_its_own_pixels(
    how: real_photo.FitMethod, photo_size: tuple[int, int], own_width: int
) -> None:
    original = file_store.save("photo.png", picture(*photo_size, (40, 60, 90)))
    fitted = file_store.save("fitted.png", picture(1080, 1920, (40, 60, 90)))
    source = real_photo.detail_source(original, how, 50, 50)

    cut = crop_with_pixels(fitted, 50, 50, closeness=2, source=source)

    assert cut.crop_width == own_width


def test_a_crop_wholly_in_a_drawn_band_holds_none_of_the_photos_pixels() -> None:
    # A wide photo shown 400 rows high in the middle of the frame, from row 760.
    original = file_store.save("photo.png", picture(1080, 400, (40, 60, 90)))
    fitted = file_store.save("fitted.png", picture(1080, 1920, (40, 60, 90)))
    source = real_photo.detail_source(original, "extended", 50, 50)

    assert photo_width(fitted, 50, 0, 2.5, source) is None
    assert photo_width(fitted, 50, 50, 2.5, source) == 432
