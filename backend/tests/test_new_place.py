"""New place: a shop photo's real product pasted over the picture model's copy of it (spec #1640
part 2). The picture model is faked by a drawing made here: the photo's product moved and
resized a little, softer and in the scene's light, on a new background. The cut-out model is
faked (tests/conftest.py): it marks what differs from the picture's plain background colour.
The four seams (not lined up, stand-in, size, relight) are faked here at their own modules."""

import io
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np
import PIL.Image
import pytest

from adforge import file_store
from agents.pause import StoppedByPause
from chat.models import Session
from gateway import catalog
from jobs import (
    copy_finder,
    new_place,
    paste_not_lined_up,
    paste_over_copy,
    paste_relight,
    paste_size,
    product_cut_out,
    real_paste,
)
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job
from jobs.product_look import Box

from .conftest import recorded, shop_owner, signed_in_client

WHITE = (255, 255, 255)
SIZE = 600
# The photo is laid half the frame's width wide, its middle halfway down.
SHARE = 0.5
CENTRE_Y = 50
PLACE = "a wooden table by a window, warm morning light"
# Spec #1688 part 7.1, word for word.
CUT_OUT_PROMPT_WITH = (
    "Image 1 is a tall frame with a real product cut out of its photo and placed on grey. Keep "
    "the product exactly as it is: do not move, turn, resize or redraw it; keep every detail, "
    "every printed word, every colour and every reflection. Replace all of the grey with the "
    "scene below, so the whole frame reads as one real photograph taken in that place and "
    "light, with the product resting, worn, held or in use naturally in it and casting a soft "
    "shadow where it touches something. Where the product reaches the frame's edge it carries "
    "on past the edge. Where the product's outline ends in a straight cut inside the frame, its "
    "photo cut it off there: draw the rest of the product past that cut in the same look, or "
    "hide the cut behind a hand or object the scene has. A chain, cord or strap joins the "
    "product exactly as the cut-out shows: continue it from its ends in the same thickness and "
    "look, the way the scene needs it (around a neck, over a surface), and add no ring, loop or "
    "connector the cut-out doesn't show. {cover} No text and no second product."
)
UNCOVERED = (
    "Things the scene lays on the product may lie on it; nothing else covers any part of it."
)
HELD = (
    "When the scene has a hand holding or using the product, draw the hand gripping it at its "
    "edges, fingers in front of the product only where they grip it, the rest of the product "
    "left uncovered."
)
# The request for a scene with no people, and for one with people.
CUT_OUT_PROMPT = CUT_OUT_PROMPT_WITH.format(cover=UNCOVERED)
CUT_OUT_PROMPT_HELD = CUT_OUT_PROMPT_WITH.format(cover=HELD)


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
    shape: str = "box",
    *,
    shadow: bool = False,
    spots: bool = False,
    background: tuple[int, int, int] = WHITE,
    size: tuple[int, int] = (SIZE, SIZE),
) -> tuple[np.ndarray, np.ndarray]:
    """A photo of the product alone on a plain `background`, and where the product is in it."""
    height, width = size
    photo = np.full((height, width, 3), background, np.uint8)
    product = np.zeros((height, width), bool)
    ys, xs = np.mgrid[:height, :width]
    if shape == "box":
        product[140:460, 170:430] = True
    elif shape == "tall":  # a narrow product most of the photo's height
        product[40 : height - 40, width // 2 - 80 : width // 2 + 80] = True
    else:  # a ring: a broad band round a large opening
        distance = np.hypot(ys - 300, xs - 300)
        product[(distance > 110) & (distance < 210)] = True
    if shadow:
        # A soft cast shadow to the right of the product, fading smoothly into the white.
        fade = np.exp(-(((xs - 470) / 30.0) ** 2) - ((ys - 300) / 120.0) ** 2)
        photo = (photo.astype(np.float32) * (1 - 0.35 * fade[..., None])).astype(np.uint8)
    photo[product] = printed(height, width)[product]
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


def laid(photo: np.ndarray, share: float = SHARE, centre_y: int = CENTRE_Y) -> np.ndarray:
    """Photo pixels to frame pixels, where the canvas lays the photo."""
    height, width = photo.shape[:2]
    placed = new_place.placement((width, height), share, centre_y)
    return floats([[placed.width / width, 0, placed.left], [0, placed.height / height, placed.top]])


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


def made(photo: np.ndarray, place: str = PLACE, **kwargs: Any) -> new_place.NewPlace:
    return new_place.make(None, saved(photo), place, SHARE, CENTRE_Y, **kwargs)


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


def the_same_print(
    result: new_place.NewPlace, photo: np.ndarray, product: np.ndarray, truth: np.ndarray
) -> bool:
    rows, columns = middle_of(product, truth)
    pasted = opened(result.file)[rows, columns].astype(np.float32)
    own = own_pixels(photo, truth)[rows, columns].astype(np.float32)
    return bool(np.abs(pasted - own).mean() < 6)


# --- Finding the copy and the tight paste ---


def test_a_copy_drawn_where_it_was_laid_is_pasted_with_the_photos_own_print(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))

    result = made(photo)

    assert result.lined_up
    assert result.found == "near where it was laid"
    assert result.scale == pytest.approx(1.0, abs=0.01)
    assert result.error is not None and result.error <= 2
    assert result.points >= new_place.LEAST_POINTS
    assert the_same_print(result, photo, product, truth)


def test_a_copy_slid_and_drawn_bigger_is_found_near_where_it_was_laid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = moved(laid(photo), dx=40, dy=-30, size=1.15)
    drawn_by(monkeypatch, drawing(photo, product, truth))

    result = made(photo)

    assert result.lined_up
    assert result.found == "near where it was laid"
    assert result.shift_x == pytest.approx(40, abs=2)
    assert result.shift_y == pytest.approx(-30, abs=2)
    assert result.scale == pytest.approx(1.15, abs=0.01)
    assert result.pasted_scale == pytest.approx(1.15, abs=0.01)
    assert the_same_print(result, photo, product, truth)


def test_a_copy_on_the_other_side_of_the_frame_is_found_by_points_over_the_whole_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = moved(laid(photo), dx=0, dy=-600, size=0.9)
    drawn_by(monkeypatch, drawing(photo, product, truth))

    result = made(photo)

    assert result.lined_up
    assert result.found.startswith("by matching points over the whole frame, after: ")
    assert result.shift_y == pytest.approx(-600, abs=2)
    assert the_same_print(result, photo, product, truth)


def test_a_small_product_laid_under_half_its_photo_size_is_found_and_pasted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    share = 0.25
    truth = moved(laid(photo, share), dx=6, dy=4, size=1.05)
    assert truth[0, 0] < new_place.SMALL_SCALE
    drawn_by(monkeypatch, drawing(photo, product, truth))

    result = new_place.make(None, saved(photo), PLACE, share, CENTRE_Y)

    assert result.lined_up
    assert result.scale == pytest.approx(1.05, abs=0.02)
    assert result.body_box is not None
    left, top, right, bottom = result.body_box
    expected = real_paste.box_in_frame(product.astype(np.uint8) * 255, truth)
    assert abs(left - expected[0]) <= 3 and abs(top - expected[1]) <= 3
    assert abs(right - expected[2]) <= 3 and abs(bottom - expected[3]) <= 3


def test_the_enlarged_cut_lines_up_a_small_product_the_plain_line_up_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    share = 0.25
    truth = moved(laid(photo, share), dx=6, dy=4, size=1.05)
    picture = drawing(photo, product, truth)
    body = product.astype(np.uint8) * 255
    tried: list[int] = []
    line_up = new_place._line_up

    def only_enlarged(photo: Any, mask: Any, scene: Any, start: Any) -> Any:
        tried.append(scene.shape[0])
        if scene.shape[0] == FRAME_HEIGHT:
            return "only 3 matching points"
        return line_up(photo, mask, scene, start)

    monkeypatch.setattr(new_place, "_line_up", only_enlarged)
    bgr = np.ascontiguousarray(photo[:, :, ::-1])

    found = new_place._closer_line_up(bgr, body, picture[:, :, ::-1].copy(), laid(photo, share))

    assert not isinstance(found, str)
    assert len(tried) == 2 and tried[1] != FRAME_HEIGHT
    assert found.matrix[0, 0] == pytest.approx(truth[0, 0], rel=0.02)
    assert found.matrix[0, 2] == pytest.approx(truth[0, 2], abs=2)


def seam_a_gives_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seam A (a loose paste, tests/test_paste_not_lined_up.py) adds no paste and no reason, so
    the flow's own handling of a copy that isn't lined up is seen."""
    monkeypatch.setattr(paste_not_lined_up, "paste_not_lined_up", Recorder(""))


def fake_found(
    monkeypatch: pytest.MonkeyPatch, matrix: np.ndarray, error: float, points: int = 40
) -> None:
    def find_copy(*_: Any) -> tuple[real_paste.Fit, str]:
        return real_paste.Fit(floats(matrix), error, points), "near where it was laid"

    monkeypatch.setattr(new_place, "find_copy", find_copy)


def test_a_line_up_that_shrinks_the_product_to_a_point_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seam_a_gives_nothing(monkeypatch)
    photo, product = photo_with()
    picture = drawing(photo, product, laid(photo))
    drawn_by(monkeypatch, picture)
    fake_found(monkeypatch, moved(laid(photo), 0, 0, 0.2), error=0.5)

    result = made(photo)

    assert not result.lined_up
    assert result.note == (
        "the line-up shrank the product to 0.20 of the laid size; no finder to box the model's copy"
    )
    assert np.array_equal(opened(result.file), picture)


@pytest.mark.parametrize(("shape", "lined_up"), [("tall", True), ("box", False)])
def test_the_error_limit_grows_with_the_products_height_in_the_frame(
    monkeypatch: pytest.MonkeyPatch, shape: str, lined_up: bool
) -> None:
    seam_a_gives_nothing(monkeypatch)
    size = (1200, 600) if shape == "tall" else (SIZE, SIZE)
    photo, product = photo_with(shape, size=size)
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    fake_found(monkeypatch, truth, error=4.0)
    body = product.astype(np.uint8) * 255
    _, top, _, bottom = real_paste.box_in_frame(body, truth)
    assert (0.01 * (bottom - top) > 4.0) == lined_up

    result = made(photo)

    assert result.lined_up == lined_up
    if not lined_up:
        assert result.note == "line-up error 4.0 px; no finder to box the model's copy"
        assert result.error == 4.0


def test_most_error_is_three_px_or_one_percent_of_the_bodys_height() -> None:
    body = np.zeros((1000, 200), np.uint8)
    body[100:900, 50:150] = 255
    assert new_place.most_error(body, floats([[1, 0, 0], [0, 1, 0]])) == pytest.approx(8.0)
    assert new_place.most_error(body, floats([[0.2, 0, 0], [0, 0.2, 0]])) == 3.0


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


def test_no_colour_of_the_photos_background_is_pasted_round_the_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pink = (235, 120, 170)
    photo, product = photo_with(background=pink)
    truth = moved(laid(photo), 6, -4, 1.0)
    drawn_by(monkeypatch, drawing(photo, product, truth))

    result = made(photo)

    assert result.lined_up
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    inside = cv2.warpAffine(product.astype(np.uint8), truth, size, flags=cv2.INTER_NEAREST)
    ring = (cv2.dilate(inside, np.ones((7, 7), np.uint8)) > 0) & (inside == 0)
    near_pink = np.abs(opened(result.file)[ring].astype(int) - pink).max(axis=1) < 40
    assert not near_pink.any()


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


def test_a_cleanly_pasted_product_says_nothing_and_records_where_it_was_pasted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = moved(laid(photo), 4, 2, 1.0)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    photo_key = saved(photo)

    result = new_place.make(None, photo_key, PLACE, SHARE, CENTRE_Y)

    assert result.lined_up
    assert result.drawn_share < new_place.NOTED_DRAWN_SHARE
    assert result.note == ""
    assert result.photo == photo_key
    assert result.matrix is not None
    assert np.allclose(floats(result.matrix), truth, atol=1.0)
    assert np.array_equal(product_cut_out.open_mask(result.body_mask) > 0, product)
    assert result.loose == "" and result.sized == "" and result.relit == ""
    assert result.warp is None and result.person is None and result.true_scale is None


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


def test_a_copy_drawn_stretched_with_no_loose_paste_is_kept_as_drawn_with_its_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seam_a_gives_nothing(monkeypatch)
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
    assert result.note == (
        f"line-up error {result.error:.1f} px; no finder to box the model's copy"
    )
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


def test_a_much_smaller_paste_is_not_grainy(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    small = moved(laid(photo), 0, 0, 0.5)
    picture = drawing(photo, product, small)
    bgr = np.ascontiguousarray(photo[:, :, ::-1])
    body = product.astype(np.uint8) * 255

    pasted, _ = real_paste.pasted(bgr, body, picture[:, :, ::-1].copy(), small)

    rows, columns = middle_of(product, small, margin=12)
    averaged = cv2.resize(bgr, None, fx=small[0, 0], fy=small[0, 0], interpolation=cv2.INTER_AREA)
    shrunk = cv2.warpAffine(
        averaged,
        floats([[1, 0, small[0, 2]], [0, 1, small[1, 2]]]),
        (FRAME_WIDTH, FRAME_HEIGHT),
        flags=cv2.INTER_LANCZOS4,
    )
    difference = np.abs(pasted[rows, columns].astype(int) - shrunk[rows, columns]).mean()
    assert difference < 6


# --- The request, the canvas and the drawing call ---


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

    again = made(photo, drawn_before=saved(picture))

    assert len(calls) == 1
    assert again.lined_up
    assert np.array_equal(opened(again.file), opened(first.file))


def test_the_canvas_lays_only_the_product_never_the_photos_background(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with(background=(235, 120, 170))
    truth = laid(photo)
    calls = drawn_by(monkeypatch, drawing(photo, product, truth))

    made(photo)

    canvas = opened(calls[0]["pictures"][0])
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    inside = cv2.warpAffine(product.astype(np.uint8), truth, size, flags=cv2.INTER_NEAREST) > 0
    outside = ~(cv2.dilate(inside.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0)
    assert (canvas[outside] == 128).all()
    rows, columns = middle_of(product, truth)
    assert (
        np.abs(canvas[rows, columns].astype(int) - own_pixels(photo, truth)[rows, columns]).mean()
        < 6
    )


def test_the_request_texts_read_as_the_spec_gives_them() -> None:
    assert new_place.CUT_OUT_PROMPT == CUT_OUT_PROMPT_WITH
    assert new_place.UNCOVERED == UNCOVERED
    assert new_place.HELD == HELD


def test_the_request_with_no_people(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    calls = drawn_by(monkeypatch, drawing(photo, product, laid(photo)))

    result = made(photo, place="a  stone   ledge,\nlate sun", mm=24.0)

    assert result.prompt == (
        CUT_OUT_PROMPT + " No people and no hands.\nScene: a stone ledge, late sun"
    )
    assert calls[0]["prompt"] == result.prompt


def test_the_request_with_people_and_a_known_size(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    drawn_by(monkeypatch, drawing(photo, product, laid(photo)))

    result = made(photo, place="a sunny street", no_people=False, mm=24.04)

    assert result.prompt == (
        CUT_OUT_PROMPT_HELD
        + " The product is about 24 mm at its longest; draw any person, hand or "
        "face at the real size that goes with it.\nScene: a sunny street"
    )


def test_the_request_with_people_and_a_scale_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    drawn_by(monkeypatch, drawing(photo, product, laid(photo)))
    scale = " The frame shows about 30 cm across: a neck and shoulders."

    result = made(photo, place="a sunny street", no_people=False, mm=24.0, scale=scale)

    assert result.prompt == CUT_OUT_PROMPT_HELD + scale + "\nScene: a sunny street"


def test_the_request_with_two_cast_pictures_sends_them_after_the_canvas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    calls = drawn_by(monkeypatch, drawing(photo, product, laid(photo)))
    woman, room = saved(scene()), saved(scene((0.9, 0.9, 0.9)))

    result = made(
        photo,
        place="a sunny street",
        no_people=False,
        people=[(woman, "the woman to show"), (room, "the room to match")],
    )

    assert result.prompt == (
        CUT_OUT_PROMPT_HELD
        + " Image 2: the woman to show Image 3: the room to match\nScene: a sunny street"
    )
    assert calls[0]["pictures"][1:] == [woman, room]


# --- The four seams, faked at their own modules ---


def nothing_lines_up(monkeypatch: pytest.MonkeyPatch) -> tuple[np.ndarray, np.ndarray]:
    """A photo whose copy is nowhere to be found in a plain drawing."""
    photo, product = photo_with()
    drawn_by(monkeypatch, scene())
    return photo, product


class Recorder:
    """A fake seam function: records what it was given and answers `answer` (or raises it)."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    def __call__(self, *_: Any, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer(**kwargs) if callable(self.answer) else self.answer


def test_the_size_and_relight_seams_do_nothing_by_default() -> None:
    picture = scene()
    body = np.zeros((10, 10), np.uint8)
    matrix = floats([[1, 0, 0], [0, 1, 0]])
    unchanged = paste_size.to_true_size(
        photo=picture,
        soft=body,
        body=body,
        scene=picture,
        pasted=picture,
        matrix=matrix,
        paste_again=lambda scene, matrix: scene,
        laid=0.5,
        true_size=True,
        measure_person=None,
        mm=None,
        later=False,
        true_scale=None,
        drawing="x.png",
    )
    assert unchanged == paste_size.Unchanged(true_scale=0.5)
    out, words = paste_relight.relit_or_plain(
        job=None, picture=picture, solid=body, matrix=matrix, what="starting picture", covered=None
    )
    assert out is picture and words == ""


def test_a_loose_paste_from_seam_a_is_the_result(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    truth = moved(laid(photo), 3, 3, 1.0)
    drawn_by(monkeypatch, scene())
    loose_picture = np.full((FRAME_HEIGHT, FRAME_WIDTH, 3), 77, np.uint8)
    again = Recorder(None)
    seam_a = Recorder(
        paste_not_lined_up.LoosePaste(
            picture=loose_picture,
            fit=real_paste.Fit(truth, 2.5, 9),
            found="best same-shape fit, after: why",
            loose="the model's copy didn't line up",
            paste_again=lambda scene, matrix: again(scene=scene, matrix=matrix),
        )
    )
    seam_b = Recorder(paste_size.Unchanged())
    seam_s = Recorder("")
    monkeypatch.setattr(paste_not_lined_up, "paste_not_lined_up", seam_a)
    monkeypatch.setattr(paste_size, "to_true_size", seam_b)
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", seam_s)
    photo_key = saved(photo)

    result = new_place.make(
        None,
        photo_key,
        PLACE,
        SHARE,
        CENTRE_Y,
        locate=lambda _key: None,
    )

    (asked,) = seam_a.calls
    assert asked["too_loose"] is None
    assert "no matching points in the drawing" in asked["why"]
    assert asked["drawing"] != photo_key and np.array_equal(opened(asked["drawing"]), scene())
    assert asked["locate"] is not None
    assert np.allclose(asked["start"], laid(photo))
    assert result.lined_up
    assert result.found == "best same-shape fit, after: why"
    assert result.loose == "the model's copy didn't line up"
    assert result.drawn_share == 0.0
    assert result.error == 2.5 and result.points == 9
    assert np.array_equal(opened(result.file), loose_picture)
    # Seam B is handed the loose paste and its own way of pasting again.
    (sized,) = seam_b.calls
    assert sized["pasted"] is loose_picture
    sized["paste_again"](scene(), truth)
    assert len(again.calls) == 1
    assert seam_s.calls == []


def test_a_too_loose_fit_is_handed_to_seam_a(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    fake_found(monkeypatch, truth, error=5.5, points=30)
    seam_a = Recorder("no sane fit")
    monkeypatch.setattr(paste_not_lined_up, "paste_not_lined_up", seam_a)

    result = made(photo)

    (asked,) = seam_a.calls
    assert asked["why"] == "line-up error 5.5 px"
    assert asked["too_loose"].error == 5.5
    assert not result.lined_up
    assert result.note == "line-up error 5.5 px; no sane fit; no finder to box the model's copy"
    assert result.error == 5.5 and result.points == 30


def stand_in_answer(scale: float = 0.4) -> paste_over_copy.StandIn:
    solid = np.zeros((SIZE, SIZE), np.uint8)
    solid[150:450, 180:420] = 255
    covered = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.float32)
    covered[900:1000, 500:600] = 1.0
    return paste_over_copy.StandIn(
        picture=np.full((FRAME_HEIGHT, FRAME_WIDTH, 3), 99, np.uint8),
        matrix=floats([[scale, 0, 400], [0, scale, 800]]),
        solid=solid,
        loose="the model's copy didn't line up with the photo, so it was covered",
        true_size=True,
        covered=covered,
    )


def test_seam_a_giving_a_reason_asks_the_stand_in_and_its_paste_is_relit_with_the_cover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = nothing_lines_up(monkeypatch)
    standing = stand_in_answer()
    monkeypatch.setattr(paste_not_lined_up, "paste_not_lined_up", Recorder("no outline fit"))
    seam_s = Recorder(standing)
    seam_c = Recorder(lambda **kwargs: (kwargs["picture"], "relit to the scene"))
    seam_b = Recorder(paste_size.Unchanged())
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", seam_s)
    monkeypatch.setattr(paste_relight, "relit_or_plain", seam_c)
    monkeypatch.setattr(paste_size, "to_true_size", seam_b)
    measure = Recorder(None)

    result = made(photo, measure_person=measure, mm=20.0, true_size=True)

    (asked,) = seam_s.calls
    assert asked["why"].endswith("; no outline fit")
    assert asked["measure_person"] is measure and asked["mm"] == 20.0
    assert asked["true_scale"] == pytest.approx(laid(photo)[0, 0])
    assert asked["by_person"] is False
    assert result.lined_up
    assert result.found == f"{new_place.STAND_IN}, after: {asked['why']}"
    assert result.loose == standing.loose
    laid_scale = float(laid(photo)[0, 0])
    assert result.scale == pytest.approx(0.4 / laid_scale)
    assert result.pasted_scale == pytest.approx(0.4 / laid_scale)
    assert result.true_scale == pytest.approx(0.4)
    assert np.array_equal(product_cut_out.open_mask(result.body_mask), standing.solid)
    assert result.relit == "relit to the scene"
    (relit,) = seam_c.calls
    assert relit["covered"] is standing.covered
    assert relit["solid"] is standing.solid
    assert relit["what"] == "starting picture"
    assert seam_b.calls == []


def test_seam_a_and_the_stand_in_both_giving_reasons_keep_the_drawing_with_both(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = nothing_lines_up(monkeypatch)
    monkeypatch.setattr(paste_not_lined_up, "paste_not_lined_up", Recorder("no outline fit"))
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", Recorder("the finder saw nothing"))
    seam_c = Recorder(lambda **kwargs: (kwargs["picture"], "relit"))
    monkeypatch.setattr(paste_relight, "relit_or_plain", seam_c)

    result = made(photo)

    assert not result.lined_up
    assert result.note.endswith("; no outline fit; the finder saw nothing")
    assert "no matching points in the drawing" in result.note
    assert np.array_equal(opened(result.file), scene())
    assert seam_c.calls == []


def test_seam_b_resizing_the_picture_is_the_result(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    resized_picture = np.full((FRAME_HEIGHT, FRAME_WIDTH, 3), 55, np.uint8)
    smaller = moved(truth, 0, 0, 0.8)
    seam_b = Recorder(
        paste_size.Resized(
            picture=resized_picture,
            matrix=smaller,
            warp=(540.0, 960.0, 0.8, 200.0, 400.0),
            said="the model drew the product 1.25 times its true size",
            true_scale=float(smaller[0, 0]),
            person={"measure": "x"},
        )
    )
    monkeypatch.setattr(paste_size, "to_true_size", seam_b)
    measure = Recorder(None)

    result = made(photo, true_size=True, measure_person=measure, mm=30.0)

    (asked,) = seam_b.calls
    assert asked["laid"] == pytest.approx(truth[0, 0])
    assert asked["true_size"] is True and asked["later"] is False
    assert asked["measure_person"] is measure and asked["mm"] == 30.0
    assert np.allclose(asked["matrix"], truth, atol=1.0)
    assert np.allclose(floats(result.matrix), smaller)
    assert result.warp == (540.0, 960.0, 0.8, 200.0, 400.0)
    assert result.sized == "the model drew the product 1.25 times its true size"
    assert result.true_scale == pytest.approx(smaller[0, 0])
    assert result.pasted_scale == pytest.approx(0.8, abs=0.01)
    assert result.person == {"measure": "x"}
    assert np.array_equal(opened(result.file), resized_picture)
    assert result.body_box == real_paste.box_in_frame(product.astype(np.uint8) * 255, smaller)


def test_the_tight_paste_again_pastes_the_real_product_at_a_new_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    seam_b = Recorder(paste_size.Unchanged())
    monkeypatch.setattr(paste_size, "to_true_size", seam_b)
    made(photo)
    elsewhere = moved(truth, 30, 30, 0.9)

    again = seam_b.calls[0]["paste_again"](scene()[:, :, ::-1].copy(), elsewhere)

    rows, columns = middle_of(product, elsewhere)
    own = own_pixels(photo, elsewhere)[rows, columns][:, :, ::-1].astype(np.float32)
    assert np.abs(again[rows, columns].astype(np.float32) - own).mean() < 8


def cannot(true_scale: float = 0.3, by_person: bool = True) -> paste_size.CannotResize:
    return paste_size.CannotResize(
        said="the product is drawn about 1.40 times its real size; code can't resize it here",
        true_scale=true_scale,
        by_person=by_person,
        person={"measure": "by the neck"},
    )


def test_seam_b_unable_to_resize_asks_the_stand_in_at_the_true_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    monkeypatch.setattr(paste_size, "to_true_size", Recorder(cannot()))
    standing = stand_in_answer()
    seam_s = Recorder(standing)
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", seam_s)
    finder = Recorder(None)

    result = made(photo, measure_person=Recorder(None), mm=20.0, locate=finder)

    (asked,) = seam_s.calls
    assert asked["why"] == cannot().said
    assert asked["true_scale"] == 0.3 and asked["by_person"] is True
    assert asked["measure_person"] is None
    box = asked["locate"]("any.png")
    left, top, right, bottom = real_paste.box_in_frame(product.astype(np.uint8) * 255, truth)
    assert box == Box(
        left=left / FRAME_WIDTH,
        top=top / FRAME_HEIGHT,
        right=right / FRAME_WIDTH,
        bottom=bottom / FRAME_HEIGHT,
    )
    assert finder.calls == []
    assert result.found == f"{new_place.STAND_IN}, after: {cannot().said}"
    assert result.person == {"measure": "by the neck"}
    assert np.array_equal(opened(result.file), standing.picture)


def test_seam_b_unable_to_resize_and_no_stand_in_keeps_the_paste_with_the_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    monkeypatch.setattr(paste_size, "to_true_size", Recorder(cannot()))
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", Recorder("no copy in the box"))

    result = made(photo)

    assert result.lined_up
    assert result.found == "near where it was laid"
    assert result.sized == cannot().said
    assert result.true_scale == 0.3
    assert result.person == {"measure": "by the neck"}
    assert the_same_print(result, photo, product, truth)


def test_seam_c_runs_last_and_its_words_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    relit_picture = np.full((FRAME_HEIGHT, FRAME_WIDTH, 3), 33, np.uint8)
    seam_c = Recorder((relit_picture, "code relit the pasted product"))
    monkeypatch.setattr(paste_relight, "relit_or_plain", seam_c)

    result = made(photo)

    (asked,) = seam_c.calls
    assert asked["covered"] is None and asked["what"] == "starting picture"
    assert np.array_equal(asked["solid"] > 0, product)
    assert result.relit == "code relit the pasted product"
    assert np.array_equal(opened(result.file), relit_picture)


@pytest.mark.parametrize("seam", ["a", "s"])
def test_a_seam_a_or_s_that_raises_is_a_reason_naming_the_error(
    monkeypatch: pytest.MonkeyPatch, seam: str
) -> None:
    photo, _ = nothing_lines_up(monkeypatch)
    broken = Recorder(ValueError("bad"))
    if seam == "a":
        monkeypatch.setattr(paste_not_lined_up, "paste_not_lined_up", broken)
    else:
        monkeypatch.setattr(paste_over_copy, "paste_over_copy", broken)

    result = made(photo)

    assert not result.lined_up
    assert "failed (ValueError)" in result.note
    assert np.array_equal(opened(result.file), scene())


def test_a_seam_b_that_raises_keeps_the_paste(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    monkeypatch.setattr(paste_size, "to_true_size", Recorder(RuntimeError("no")))

    result = made(photo, true_size=True)

    assert result.lined_up and result.sized == "" and result.warp is None
    # The size the photo was laid at is still its true size.
    assert result.true_scale == pytest.approx(truth[0, 0])
    assert the_same_print(result, photo, product, truth)


def test_a_seam_c_that_raises_keeps_the_plain_paste(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    truth = laid(photo)
    drawn_by(monkeypatch, drawing(photo, product, truth))
    monkeypatch.setattr(paste_relight, "relit_or_plain", Recorder(RuntimeError("no")))

    result = made(photo)

    assert result.lined_up and result.relit == ""
    assert the_same_print(result, photo, product, truth)


def test_a_pause_during_seam_c_stops_the_step(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product = photo_with()
    drawn_by(monkeypatch, drawing(photo, product, laid(photo)))
    monkeypatch.setattr(paste_relight, "relit_or_plain", Recorder(StoppedByPause("Paused.")))

    with pytest.raises(StoppedByPause):
        made(photo)


# --- A picture made from a pasted one, and pasting again at a known place ---


def a_pasted_source(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[np.ndarray, np.ndarray, new_place.NewPlace]:
    photo, product = photo_with()
    drawn_by(monkeypatch, drawing(photo, product, laid(photo)))
    return photo, product, made(photo)


def test_a_product_moved_30_px_in_a_new_drawing_is_found_and_pasted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product, source = a_pasted_source(monkeypatch)
    near = floats(source.matrix)
    truth = moved(near, 30, -10, 1.0)
    edited = saved(drawing(photo, product, truth, light=(0.9, 0.85, 0.8)))

    again = new_place.find_and_paste(
        source.photo, source.body_mask, edited, near, name="edited-real.png"
    )

    assert isinstance(again, new_place.Repasted)
    assert again.found == "near where it was laid"
    assert np.allclose(again.matrix, truth, atol=1.0)
    assert again.body_box == real_paste.box_in_frame(product.astype(np.uint8) * 255, again.matrix)
    assert again.warp is None and again.sized == "" and again.relit == ""
    rows, columns = middle_of(product, truth)
    own = own_pixels(photo, truth)[rows, columns].astype(np.float32)
    assert sharpness(opened(again.file)[rows, columns]) > 0.6 * sharpness(own.astype(np.uint8))


def test_an_unreadable_file_gives_the_reason() -> None:
    near = floats([[1, 0, 0], [0, 1, 0]])

    again = new_place.find_and_paste(
        "missing.png", "missing-body.png", "missing-drawing.png", near, name="edited-real.png"
    )

    assert again == "a file could not be opened"


def test_a_handed_in_true_scale_reaches_seam_b(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, product, source = a_pasted_source(monkeypatch)
    near = floats(source.matrix)
    edited = saved(drawing(photo, product, moved(near, 10, 10, 1.0)))
    seam_b = Recorder(paste_size.Unchanged(said="about right", true_scale=0.42))
    monkeypatch.setattr(paste_size, "to_true_size", seam_b)
    measure = Recorder(None)

    again = new_place.find_and_paste(
        source.photo,
        source.body_mask,
        edited,
        near,
        name="end-picture-real.png",
        true_scale=0.42,
        measure_person=measure,
        mm=12.0,
    )

    (asked,) = seam_b.calls
    assert asked["later"] is True and asked["true_scale"] == 0.42
    assert asked["drawing"] == edited and asked["measure_person"] is measure
    assert isinstance(again, new_place.Repasted)
    assert again.sized == "about right"


def test_a_later_stand_in_says_the_size_came_from_the_picture_it_was_made_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product, source = a_pasted_source(monkeypatch)
    edited = saved(scene())
    standing = stand_in_answer()
    standing = paste_over_copy.StandIn(
        picture=standing.picture,
        matrix=standing.matrix,
        solid=standing.solid,
        loose="the real product pasted over it at true size by the frame",
        true_size=True,
        covered=standing.covered,
    )
    seam_s = Recorder(standing)
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", seam_s)
    seam_c = Recorder(lambda **kwargs: (kwargs["picture"], "relit"))
    monkeypatch.setattr(paste_relight, "relit_or_plain", seam_c)

    again = new_place.find_and_paste(
        source.photo,
        source.body_mask,
        edited,
        floats(source.matrix),
        name="edited-real.png",
        true_scale=0.3,
    )

    assert isinstance(again, new_place.Repasted)
    assert again.found.startswith(f"{new_place.STAND_IN}, after: ")
    assert again.sized == (
        "the real product pasted over it at the true size of the picture it was made from"
    )
    assert again.relit == "relit"
    assert seam_s.calls[0]["true_scale"] == 0.3
    assert seam_c.calls[0]["what"] == "edited-real.png"
    assert np.array_equal(product_cut_out.open_mask(again.body_mask), standing.solid)


def test_a_later_picture_with_nothing_found_and_no_stand_in_gives_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, source = a_pasted_source(monkeypatch)

    again = new_place.find_and_paste(
        source.photo, source.body_mask, saved(scene()), floats(source.matrix), name="x.png"
    )

    assert isinstance(again, str) and "no matching points in the drawing" in again


def test_paste_again_pastes_the_saved_body_at_a_given_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, product, source = a_pasted_source(monkeypatch)
    closer = moved(floats(source.matrix), 0, 0, 1.6)

    again = new_place.paste_again(
        source.photo,
        source.body_mask,
        saved(drawing(photo, product, closer)),
        closer,
        name="close-frame-real.png",
    )

    assert again is not None
    file, drawn_share = again
    assert drawn_share < new_place.NOTED_DRAWN_SHARE
    assert the_same_print(new_place.NewPlace(file, "", source.placed, True), photo, product, closer)
    assert (
        new_place.paste_again("missing.png", source.body_mask, file, closer, name="x.png") is None
    )


@pytest.fixture
def job(db: None) -> Job:
    return Job.start(Session.objects.create(owner=shop_owner()))


def test_a_seam_that_raises_in_an_ad_is_recorded_and_the_copy_finder_is_the_default(
    monkeypatch: pytest.MonkeyPatch, job: Job
) -> None:
    photo, _ = nothing_lines_up(monkeypatch)
    seam_a = Recorder(ValueError("bad fit"))
    monkeypatch.setattr(paste_not_lined_up, "paste_not_lined_up", seam_a)
    photo_key = saved(photo)

    result = new_place.make(job, photo_key, PLACE, SHARE, CENTRE_Y)

    assert not result.lined_up and "the loose paste failed (ValueError)" in result.note
    finder = seam_a.calls[0]["locate"]
    assert finder.func is copy_finder.locate and finder.args == (job, photo_key)
    assert job.session is not None
    (said,) = recorded(signed_in_client(), str(job.session.pk), kind="new_place_step_failed")
    assert said[1] == (
        "Pasting the real product: the loose paste failed (ValueError: bad fit); the picture "
        "was kept as it was before that step."
    )


def test_a_later_picture_whose_photo_cant_be_cut_out_gives_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, source = a_pasted_source(monkeypatch)

    def broken(_: Any) -> Any:
        raise MemoryError("no room")

    monkeypatch.setattr(product_cut_out, "infer", broken)
    monkeypatch.setattr(product_cut_out, "soft_mask", lambda _key: broken(None))

    again = new_place.find_and_paste(
        source.photo, source.body_mask, saved(scene()), floats(source.matrix), name="x.png"
    )

    assert again == "the photo's product could not be cut out (MemoryError)"


# --- Laying anywhere (spec #1688 part 6.3.4) ---


@pytest.mark.parametrize("centre_x", [-100, 0, 20, 50, 80, 100, 200])
@pytest.mark.parametrize("centre_y", [-100, 0, 50, 100, 200])
def test_a_photo_up_to_the_frames_width_stays_inside_the_frame(
    centre_x: int, centre_y: int
) -> None:
    placed = new_place.placement((400, 300), 0.6, centre_y, centre_x)

    assert placed.width == round(FRAME_WIDTH * 0.6)
    assert 0 <= placed.left and placed.left + placed.width <= FRAME_WIDTH
    assert 0 <= placed.top and placed.top + placed.height <= FRAME_HEIGHT


def test_a_photo_is_laid_where_its_middles_say() -> None:
    placed = new_place.placement((400, 400), 0.4, 30, 20)

    # 432 px wide, its middle at 20% across (216 px) and 30% down (576 px).
    assert placed == new_place.Placed(0, 360, 432, 432)
    placed = new_place.placement((400, 400), 0.2, 30, 25)
    assert placed == new_place.Placed(162, 468, 216, 216)


def test_a_photo_wider_than_the_frame_overflows_it_where_its_middles_say() -> None:
    placed = new_place.placement((1000, 500), 1.8, 50, 30)

    # 1944 x 972, its middle at 324 across and 960 down: the frame shows only a part.
    assert placed == new_place.Placed(-648, 474, 1944, 972)


def test_a_photo_taller_than_the_frame_is_shrunk_to_the_frames_height() -> None:
    placed = new_place.placement((300, 1500), 1.0, 50, 70)

    assert placed.height == FRAME_HEIGHT
    assert placed.width == round(300 * FRAME_HEIGHT / 1500)
    assert placed.left == round(FRAME_WIDTH * 0.7 - placed.width / 2)


# --- Lining up on copies of a big photo (spec #1688 part 7.2) ---


def test_a_photo_that_lines_up_at_full_size_returns_after_one_inner_run() -> None:
    photo, product = photo_with()
    body = product.astype(np.uint8) * 255
    truth = laid(photo)
    drawn = bgr(drawing(photo, product, truth))
    runs: list[tuple[int, ...]] = []

    def inner(*arguments: Any) -> tuple[Any, str]:
        runs.append(arguments[0].shape)
        return new_place.find_copy_at(*arguments)

    found, how = new_place.find_copy(bgr(photo), body, drawn, truth, inner=inner)

    assert not isinstance(found, str)
    assert how == "near where it was laid"
    assert runs == [photo.shape]


def bgr(pixels: np.ndarray) -> np.ndarray:
    return np.asarray(cv2.cvtColor(pixels, cv2.COLOR_RGB2BGR), np.uint8)


def big_photo(side: int = 3000) -> tuple[np.ndarray, np.ndarray]:
    """A big shop photo: a finely textured product (detail a frame never shows) on white."""
    rng = np.random.default_rng(11)
    photo = np.full((side, side, 3), WHITE, np.uint8)
    product = np.zeros((side, side), bool)
    top, bottom, left, right = side // 4, side * 3 // 4, side // 5, side * 4 // 5
    product[top:bottom, left:right] = True
    coarse = printed(bottom - top, right - left, seed=5).astype(np.int16)
    fine = rng.integers(-60, 60, size=coarse.shape, dtype=np.int16)
    photo[top:bottom, left:right] = np.clip(coarse + fine, 0, 255).astype(np.uint8)
    return photo, product


def test_a_big_photo_lines_up_only_on_a_copy_and_its_full_size_pixels_are_placed() -> None:
    photo, product = big_photo()
    body = product.astype(np.uint8) * 255
    share = 400 / FRAME_WIDTH
    placed = new_place.placement((3000, 3000), share, 50)
    start = floats([[placed.width / 3000, 0, placed.left], [0, placed.height / 3000, placed.top]])
    truth = moved_about(start, 3000, dx=20, dy=-15)
    small = cv2.resize(photo, (400, 400), interpolation=cv2.INTER_AREA)
    drawn = scene().copy()
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    small_matrix = truth.copy()
    small_matrix[:, :2] *= 3000 / 400
    copy = cv2.GaussianBlur(cv2.warpAffine(small, small_matrix, size), (0, 0), 1.2)
    where = cv2.warpAffine(
        cv2.resize(product.astype(np.uint8) * 255, (400, 400)), small_matrix, size
    )
    drawn[where > 127] = copy[where > 127]
    photo_bgr, scene_bgr = bgr(photo), bgr(drawn)

    full, _ = new_place.find_copy_at(photo_bgr, body, scene_bgr, start)
    found, how = new_place.find_copy(photo_bgr, body, scene_bgr, start)

    assert isinstance(full, str) or full.error > new_place.most_error(body, full.matrix)
    assert not isinstance(found, str)
    assert how.endswith("px copy of the photo")
    for corner in (floats([600, 750]), floats([2400, 2250])):
        got = found.matrix[:, :2] @ corner + found.matrix[:, 2]
        want = truth[:, :2] @ corner + truth[:, 2]
        assert np.abs(got - want).max() < 4


def moved_about(matrix: np.ndarray, side: int, *, dx: float, dy: float) -> np.ndarray:
    out = matrix.copy()
    out[:, 2] += floats([dx, dy])
    return out


def test_a_photo_that_fails_everywhere_gives_the_first_failures_reason() -> None:
    photo, product = big_photo(1600)
    body = product.astype(np.uint8) * 255
    start = floats([[0.25, 0, 340], [0, 0.25, 760]])
    reasons = iter(["first reason", "second", "third", "fourth", "fifth"])

    def inner(*_: Any) -> tuple[Any, str]:
        return next(reasons), "not found"

    found, how = new_place.find_copy(photo, body, scene(), start, inner=inner)

    assert (found, how) == ("first reason", "not found")


def test_a_collapsed_fit_on_a_copy_is_skipped() -> None:
    photo, product = big_photo(1600)
    body = product.astype(np.uint8) * 255
    start = floats([[0.25, 0, 340], [0, 0.25, 760]])
    sizes: list[tuple[int, ...]] = []

    def inner(*arguments: Any) -> tuple[Any, str]:
        sizes.append(arguments[0].shape)
        if len(sizes) == 1:
            return "no line-up at full size", "not found"
        # A fit that shrinks the product to a point on every copy.
        tiny = arguments[3].copy()
        tiny[:, :2] *= 0.1
        return real_paste.Fit(floats(tiny), 0.5, 40), "near where it was laid"

    found, _ = new_place.find_copy(photo, body, scene(), start, inner=inner)

    assert len(sizes) > 1
    assert found == "no line-up at full size"
