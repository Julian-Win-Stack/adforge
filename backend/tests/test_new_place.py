"""New place: a plain photo's own product pixels in a place and light the picture model drew
around it (#1507). The picture model is faked by a drawing made here: the photo's product
moved and resized a little, softer and in the scene's light, on a new background."""

import io
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np
import PIL.Image
import pytest

from adforge import file_store
from gateway import catalog
from jobs import new_place
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH

WHITE = (255, 255, 255)
SIZE = 600
# The photo is laid half the frame's width wide, its middle halfway down.
SHARE = 0.5
CENTRE_Y = 50


def floats(values: object) -> np.ndarray:
    return np.asarray(values, np.float32)


def saved(pixels: np.ndarray) -> str:
    out = io.BytesIO()
    PIL.Image.fromarray(pixels).save(out, format="PNG")
    return file_store.save("picture.png", out.getvalue())


def opened(key: str) -> np.ndarray:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return np.asarray(picture.convert("RGB"))


def printed(height: int, width: int, seed: int = 7) -> np.ndarray:
    """A busy, fine print: small blocks of many colours, as a label or a pattern is."""
    rng = np.random.default_rng(seed)
    blocks = rng.integers(40, 200, size=(height // 6 + 1, width // 6 + 1, 3), dtype=np.uint8)
    return np.repeat(np.repeat(blocks, 6, axis=0), 6, axis=1)[:height, :width]


def photo_with(
    shape: str = "box", *, shadow: bool = False, spots: bool = False
) -> tuple[np.ndarray, np.ndarray]:
    """A plain photo (the product alone on white) and where the product is in it."""
    photo = np.full((SIZE, SIZE, 3), WHITE, np.uint8)
    product = np.zeros((SIZE, SIZE), bool)
    ys, xs = np.mgrid[:SIZE, :SIZE]
    if shape == "box":
        product[140:460, 170:430] = True
    else:  # a ring: a broad band round a large opening
        distance = np.hypot(ys - 300, xs - 300)
        product[(distance > 110) & (distance < 210)] = True
    if shadow:
        # A soft cast shadow to the right of the product, fading smoothly into the white.
        fade = np.exp(-(((xs - 470) / 30.0) ** 2) - ((ys - 300) / 120.0) ** 2)
        photo = (photo.astype(np.float32) * (1 - 0.35 * fade[..., None])).astype(np.uint8)
    photo[product] = printed(SIZE, SIZE)[product]
    if spots:
        for y, x in ((200, 220), (300, 300), (400, 380)):
            photo[y : y + 15, x : x + 15] = WHITE
    return photo, product


def scene(light: tuple[float, float, float] = (1.0, 1.0, 1.0)) -> np.ndarray:
    """A drawn place: a smooth table-and-wall gradient, in `light` (a factor per channel)."""
    ys = np.linspace(0, 1, FRAME_HEIGHT, dtype=np.float32)[:, None, None]
    base = floats([150, 160, 170]) * (1 - ys) + floats([110, 90, 70]) * ys
    pixels = np.broadcast_to(base, (FRAME_HEIGHT, FRAME_WIDTH, 3)) * floats(light)
    return np.asarray(np.clip(pixels, 0, 255), np.uint8)


def laid(photo: np.ndarray) -> np.ndarray:
    """Photo pixels to frame pixels, where the canvas lays the photo."""
    placed = new_place.placement((SIZE, SIZE), SHARE, CENTRE_Y)
    scale = placed.width / SIZE
    return floats([[scale, 0, placed.left], [0, scale, placed.top]])


def moved(matrix: np.ndarray, dx: float, dy: float, size: float) -> np.ndarray:
    """`matrix` resized by `size` about the photo's middle, then shifted."""
    centre = floats([SIZE / 2, SIZE / 2])
    at = matrix[:, :2] @ centre + matrix[:, 2]
    out = matrix.copy()
    out[:, :2] *= size
    out[:, 2] = at - out[:, :2] @ centre + floats([dx, dy])
    return out


def drawing(
    photo: np.ndarray,
    product: np.ndarray,
    matrix: np.ndarray,
    *,
    light: tuple[float, float, float] = (1.0, 1.0, 1.0),
    background: np.ndarray | None = None,
) -> np.ndarray:
    """What the picture model gives back: its own, softer copy of the product at `matrix`, in
    the scene's light, over `background`."""
    out = (scene(light) if background is None else background).copy()
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    copy = cv2.GaussianBlur(
        cv2.warpAffine(photo, matrix, size, flags=cv2.INTER_LINEAR), (0, 0), 0.8
    )
    copy = np.clip(copy.astype(np.float32) * floats(light), 0, 255).astype(np.uint8)
    where = cv2.warpAffine(product.astype(np.uint8) * 255, matrix, size, flags=cv2.INTER_NEAREST)
    out[where > 0] = copy[where > 0]
    return out


def drawn_by(monkeypatch: pytest.MonkeyPatch, picture: np.ndarray) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def edit_picture(**kwargs: Any) -> str:
        calls.append(kwargs)
        return saved(picture)

    monkeypatch.setattr(new_place, "edit_picture", edit_picture)
    return calls


def made(photo: np.ndarray, place: str = "a wooden table by a window, warm morning light") -> Any:
    return new_place.make(None, saved(photo), place, SHARE, CENTRE_Y)  # type: ignore[arg-type]


def own_pixels(photo: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    return cv2.warpAffine(photo, matrix, (FRAME_WIDTH, FRAME_HEIGHT), flags=cv2.INTER_LANCZOS4)


def sharpness(pixels: np.ndarray) -> float:
    return float(cv2.Laplacian(cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var())


def middle_of(product: np.ndarray, matrix: np.ndarray, margin: int = 30) -> tuple[slice, slice]:
    """A box well inside the product's place in the frame."""
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    where = cv2.warpAffine(product.astype(np.uint8), matrix, size, flags=cv2.INTER_NEAREST)
    ys, xs = np.where(where > 0)
    return slice(ys.min() + margin, ys.max() - margin), slice(xs.min() + margin, xs.max() - margin)


def test_the_photos_own_print_is_pasted_where_the_model_drew_its_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = moved(laid(photo), dx=9, dy=-6, size=1.04)
    drawn_by(monkeypatch, drawing(photo, product, truth))

    result = made(photo)

    assert result.lined_up
    assert result.shift_x == pytest.approx(9, abs=2)
    assert result.shift_y == pytest.approx(-6, abs=2)
    assert result.scale == pytest.approx(1.04, abs=0.01)
    assert result.error is not None and result.error <= 2
    assert result.points >= new_place.LEAST_POINTS
    rows, columns = middle_of(product, truth)
    pasted = opened(result.file)[rows, columns].astype(np.float32)
    own = own_pixels(photo, truth)[rows, columns].astype(np.float32)
    # The same print, pixel for pixel, once the light shift (here none) is allowed for.
    assert np.abs(pasted - own).mean() < 6


def test_the_result_says_where_the_photo_was_laid_and_what_was_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    drawn_by(monkeypatch, drawing(photo, product, moved(laid(photo), 4, 3, 1.0)))

    result = made(photo, place="a  stone   ledge,\nlate sun")

    assert result.placed == new_place.placement((SIZE, SIZE), SHARE, CENTRE_Y)
    assert result.placed.width == FRAME_WIDTH // 2
    assert result.placed.left == (FRAME_WIDTH - result.placed.width) // 2
    assert result.placed.top + result.placed.height // 2 == pytest.approx(FRAME_HEIGHT / 2, abs=1)
    assert result.prompt.endswith("a stone ledge, late sun")


def test_the_inside_of_a_ring_shows_the_drawing(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with("ring")
    truth = moved(laid(photo), 5, 4, 1.02)
    picture = drawing(photo, product, truth)
    drawn_by(monkeypatch, picture)

    result = made(photo)

    assert result.lined_up
    centre = (truth[:, :2] @ floats([300, 300]) + truth[:, 2]).round().astype(int)
    x, y = centre
    inside = opened(result.file)[y - 20 : y + 20, x - 20 : x + 20].astype(np.float32)
    assert np.abs(inside - picture[y - 20 : y + 20, x - 20 : x + 20]).max() < 3


def test_the_photos_own_soft_shadow_is_not_pasted(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with(shadow=True)
    truth = moved(laid(photo), -7, 5, 0.97)
    picture = drawing(photo, product, truth)
    drawn_by(monkeypatch, picture)

    result = made(photo)

    assert result.lined_up
    x, y = (truth[:, :2] @ floats([470, 300]) + truth[:, 2]).round().astype(int)
    beside = opened(result.file)[y - 25 : y + 25, x - 8 : x + 8].astype(np.float32)
    assert np.abs(beside - picture[y - 25 : y + 25, x - 8 : x + 8]).max() < 3


def test_small_background_coloured_spots_inside_the_product_are_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with(spots=True)
    truth = moved(laid(photo), 3, -4, 1.0)
    picture = drawing(photo, product, truth)
    # The model drew the spot wrong; the photo's own white spot goes back on.
    x, y = (truth[:, :2] @ floats([307, 307]) + truth[:, 2]).round().astype(int)
    picture[y - 1 : y + 2, x - 1 : x + 2] = (200, 0, 0)
    drawn_by(monkeypatch, picture)

    result = made(photo)

    assert result.lined_up
    red, green, blue = opened(result.file)[y, x].astype(int)
    assert min(red, green, blue) > 200


def test_a_part_the_model_redrew_keeps_the_drawing_and_is_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = moved(laid(photo), 4, 2, 1.0)
    picture = drawing(photo, product, truth)
    # The model painted over part of the product: the photo's pixels would not match the
    # drawing's light there, so the drawing stays and the result says how much.
    x, y = (truth[:, :2] @ floats([300, 300]) + truth[:, 2]).round().astype(int)
    picture[y - 35 : y + 35, x - 35 : x + 35] = (200, 0, 0)
    drawn_by(monkeypatch, picture)

    result = made(photo)

    assert result.lined_up
    patch = opened(result.file)[y - 20 : y + 20, x - 20 : x + 20].astype(int)
    assert np.abs(patch - picture[y - 20 : y + 20, x - 20 : x + 20]).max() < 3
    assert result.drawn_share > new_place.NOTED_DRAWN_SHARE
    assert "of the product kept the picture model's copy" in result.note


def test_a_cleanly_pasted_product_says_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    drawn_by(monkeypatch, drawing(photo, product, moved(laid(photo), 4, 2, 1.0)))

    result = made(photo)

    assert result.lined_up
    assert result.drawn_share < new_place.NOTED_DRAWN_SHARE
    assert result.note == ""


@pytest.mark.parametrize(
    ("background", "reason"),
    [
        pytest.param(
            lambda photo, product: scene(), "no matching points in the drawing", id="plain"
        ),
        pytest.param(
            lambda photo, product: drawing(
                photo, product, moved(laid(photo), 0, 0, 1.0), background=scene()
            )[:, ::-1].copy(),
            "matching points",
            id="a mirrored copy",
        ),
    ],
)
def test_a_drawing_with_no_findable_copy_is_kept_as_drawn_and_said(
    monkeypatch: pytest.MonkeyPatch,
    background: Callable[[np.ndarray, np.ndarray], np.ndarray],
    reason: str,
) -> None:
    photo, product = photo_with()
    picture = background(photo, product)
    drawn_by(monkeypatch, picture)

    result = made(photo)

    assert not result.lined_up
    assert reason in result.note
    assert np.array_equal(opened(result.file), picture)


def test_a_photo_with_no_product_on_it_is_kept_as_drawn_and_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn_by(monkeypatch, scene())

    result = made(np.full((SIZE, SIZE, 3), WHITE, np.uint8))

    assert not result.lined_up
    assert result.note == "no product found in the photo"


def test_a_copy_drawn_stretched_is_kept_as_drawn_with_its_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    stretched = laid(photo)
    middle = stretched[1, 1] * SIZE / 2 + stretched[1, 2]
    stretched[1, 1] *= 1.12  # 12% taller than wide: no single shift and size fits it
    stretched[1, 2] = middle - stretched[1, 1] * SIZE / 2
    picture = drawing(photo, product, stretched)
    drawn_by(monkeypatch, picture)

    result = made(photo)

    assert not result.lined_up
    assert result.error is not None and result.error > new_place.MOST_ERROR
    assert result.note == f"line-up error {result.error:.1f} px"
    assert np.array_equal(opened(result.file), picture)


def test_the_pasted_product_takes_the_drawings_warm_dim_light_and_stays_sharp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = moved(laid(photo), 6, 2, 1.0)
    warm_dim = (0.85, 0.7, 0.5)
    picture = drawing(photo, product, truth, light=warm_dim)
    drawn_by(monkeypatch, picture)

    result = made(photo)

    assert result.lined_up
    rows, columns = middle_of(product, truth)
    pasted = opened(result.file)[rows, columns]
    own = own_pixels(photo, truth)[rows, columns]
    pasted_lab = cv2.cvtColor(pasted, cv2.COLOR_RGB2LAB).astype(np.float32)
    own_lab = cv2.cvtColor(own, cv2.COLOR_RGB2LAB).astype(np.float32)
    assert pasted_lab[..., 0].mean() < own_lab[..., 0].mean() - 10  # darker
    assert pasted_lab[..., 2].mean() > own_lab[..., 2].mean() + 5  # warmer (more yellow)
    assert sharpness(pasted) > 0.6 * sharpness(own)
    assert sharpness(pasted) > 1.5 * sharpness(picture[rows, columns])


def test_one_picture_call_on_its_own_purpose_and_a_drawn_answer_is_reused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    picture = drawing(photo, product, moved(laid(photo), 4, 3, 1.0))
    calls = drawn_by(monkeypatch, picture)

    first = made(photo)

    (call,) = calls
    assert call["purpose"] == new_place.PURPOSE
    assert call["keep_shape"] is True
    assert (
        catalog.MODEL_FOR_PURPOSE[new_place.PURPOSE]
        == catalog.MODEL_FOR_PURPOSE["extend_real_photo"]
    )
    (canvas,) = call["pictures"]
    assert opened(canvas).shape == (FRAME_HEIGHT, FRAME_WIDTH, 3)
    assert tuple(opened(canvas)[5, 5]) == (128, 128, 128)
    assert call["prompt"] == first.prompt

    again = new_place.make(
        None,  # type: ignore[arg-type]
        saved(photo),
        "a wooden table by a window, warm morning light",
        SHARE,
        CENTRE_Y,
        drawn_before=saved(picture),
    )

    assert len(calls) == 1
    assert again.lined_up
    assert np.array_equal(opened(again.file), opened(first.file))
