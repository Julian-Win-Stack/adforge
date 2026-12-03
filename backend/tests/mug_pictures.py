"""Product photos and drawn pictures a real vision model can see as the eval's mug.

The fixtures in conftest are one-colour blocks, fine for faked checks but read by a real
model as "solid colours", which makes it give up on the product (ticket #1129)."""

import io

import PIL.Image
import PIL.ImageDraw

SAGE = (143, 170, 140)
DARK_SAGE = (104, 130, 101)
CREAM = (236, 229, 206)
WOOD = (176, 136, 96)
SKIN = (224, 182, 150)


def _png(picture: PIL.Image.Image) -> bytes:
    file = io.BytesIO()
    picture.save(file, format="PNG")
    return file.getvalue()


def _mug(
    draw: PIL.ImageDraw.ImageDraw,
    left: int,
    top: int,
    width: int,
    height: int,
    *,
    handle: bool = True,
    body: tuple[int, int, int] = SAGE,
) -> None:
    """A stoneware mug, with a broad curved handle on its right when `handle`."""
    rim = height // 8
    if handle:
        hx, hy = left + width - width // 10, top + height // 5
        draw.ellipse(
            (hx, hy, hx + width // 2, hy + height // 2),
            outline=DARK_SAGE,
            width=max(6, width // 9),
        )
    draw.rectangle((left, top + rim // 2, left + width, top + height - rim // 2), fill=body)
    draw.ellipse((left, top + height - rim, left + width, top + height), fill=body)
    draw.ellipse((left, top, left + width, top + rim), fill=DARK_SAGE, outline=body, width=4)


def mug_photo(width: int, height: int, *, side: bool) -> bytes:
    """The mug alone on a cream background: from the front, its handle turned away and out
    of view, or from the side, the handle in view."""
    picture = PIL.Image.new("RGB", (width, height), CREAM)
    size = min(width, height)
    left, top = width // 2 - size // 3, height // 2 - size // 3
    _mug(PIL.ImageDraw.Draw(picture), left, top, size // 2, size * 2 // 3, handle=side)
    return _png(picture)


def mug_scene(
    width: int = 576, height: int = 1024, *, handle: bool = True, shade: int = 0
) -> bytes:
    """A drawn portrait scene: the mug on a wooden table beside a hand. `shade` tints the mug
    slightly, so each drawing differs from the last."""
    picture = PIL.Image.new("RGB", (width, height), CREAM)
    draw = PIL.ImageDraw.Draw(picture)
    draw.rectangle((0, height * 3 // 5, width, height), fill=WOOD)
    body = (SAGE[0], SAGE[1], min(255, SAGE[2] + shade % 24))
    _mug(draw, width * 2 // 5, height * 2 // 5, width // 3, height // 4, handle=handle, body=body)
    hand = (width // 10, height * 9 // 20, width * 3 // 10, height * 13 // 20)
    draw.rounded_rectangle(hand, radius=width // 12, fill=SKIN)
    return _png(picture)


MUG_FRONT_PHOTO = mug_photo(400, 300, side=False)
MUG_SIDE_PHOTO = mug_photo(1600, 1200, side=True)
