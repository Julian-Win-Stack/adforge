"""A still shot's crop stays inside its starting picture, even centred on an edge."""

import io

import PIL.Image
import pytest

from adforge import file_store
from agents.scene_agent.still_shot import crop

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
    ("centre_x", "centre_y", "closeness", "top_left", "bottom_right"),
    [
        (50, 50, 2.5, (76, 76), (178, 178)),  # x and y both cover pixels 90 through 209.
        (0, 0, 2.5, (0, 0), (101, 101)),  # x and y both cover pixels 0 through 119.
        (100, 100, 2.5, (153, 153), (255, 255)),  # x and y both cover pixels 180 through 299.
        (0, 50, 1.5, (0, 42), (169, 212)),  # Clamp x on the left edge without shifting y.
    ],
    ids=["centre", "top-left", "bottom-right", "left-edge"],
)
def test_a_crop_keeps_the_selected_closeness_inside_the_picture(
    centre_x: int,
    centre_y: int,
    closeness: float,
    top_left: tuple[int, int],
    bottom_right: tuple[int, int],
) -> None:
    cut = _opened(crop(_gradient(), centre_x, centre_y, closeness))

    assert cut.size == (SIZE, SIZE)
    for (x, y), (red, green) in [((0, 0), top_left), ((SIZE - 1, SIZE - 1), bottom_right)]:
        got = cut.getpixel((x, y))
        assert isinstance(got, tuple)
        assert abs(got[0] - red) <= 6 and abs(got[1] - green) <= 6, (x, y, got)
