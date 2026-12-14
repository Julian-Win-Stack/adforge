"""Seam A: the real product pasted when the picture model's copy doesn't line up tightly (spec
#1640 part 3). Pictures are made here: a shop photo of a product on white, and a drawing (a
smooth gradient, or a weave) with the model's copy in it, moved, resized, split or grown. The
copy finder is a function the test hands in; the drawing call is faked through `make`."""

from typing import Any

import cv2
import numpy as np
import pytest

from jobs import paste_not_lined_up, real_paste
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.paste_not_lined_up import (
    LoosePaste,
    copy_past,
    loose_fit,
    loose_insane,
    paste_anyway,
    shape_fit,
    shape_or_boxed_fit,
    textured,
)
from jobs.product_look import Box

from .test_new_place import (
    WHITE,
    Recorder,
    drawing,
    drawn_by,
    floats,
    laid,
    made,
    moved,
    opened,
    photo_with,
    scene,
)

FRAME = (FRAME_WIDTH, FRAME_HEIGHT)
RED = (40, 40, 200)  # BGR, as the module's pixels are; the photos here are the same both ways.


def flat_photo(
    shape: str = "shield", colour: tuple[int, int, int] = RED, size: int = 300
) -> tuple[np.ndarray, np.ndarray]:
    """A photo of a flat one-colour product (no matching points) on white, and its body."""
    photo = np.full((size, size, 3), WHITE, np.uint8)
    body = np.zeros((size, size), np.uint8)
    middle = size // 2
    if shape == "shield":
        corners = np.array([[60, 40], [240, 40], [240, 170], [150, 270], [60, 170]]) * size / 300
        cv2.fillPoly(body, [corners.astype(np.int32)], 255)
    elif shape == "disk":
        cv2.circle(body, (middle, middle), int(size * 0.4), 255, -1)
    else:  # a square
        body[size // 5 : size - size // 5, size // 5 : size - size // 5] = 255
    rng = np.random.default_rng(3)
    noise = rng.integers(-3, 4, size=photo.shape)
    tinted = np.clip(np.asarray(colour)[None, None, :] + noise, 0, 255).astype(np.uint8)
    photo[body > 0] = tinted[body > 0]
    return photo, body


def at_scale(scale: float, x: float, y: float, size: int = 300) -> np.ndarray:
    """Photo pixels to frame pixels: the photo's middle at (x, y), `scale` times its size."""
    return floats([[scale, 0, x - scale * size / 2], [0, scale, y - scale * size / 2]])


def drawn(
    photo: np.ndarray, body: np.ndarray, matrix: np.ndarray, base: np.ndarray | None = None
) -> np.ndarray:
    """The model's softer copy of the product at `matrix` over `base` (the gradient)."""
    return drawing(photo, body > 0, matrix, background=base)


def warped(body: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    return cv2.warpAffine(body, matrix, FRAME, flags=cv2.INTER_LINEAR) > 127


def lands_on(body: np.ndarray, matrix: np.ndarray, truth: np.ndarray) -> bool:
    """Whether the body at `matrix` lies where it lies at `truth`, within 3 px on every side."""
    found, true = real_paste.box_in_frame(body, matrix), real_paste.box_in_frame(body, truth)
    return all(abs(a - b) <= 3 for a, b in zip(found, true, strict=True))


def ring_around(real: np.ndarray, inner: int, outer: int) -> np.ndarray:
    def grown(radius: int) -> np.ndarray:
        disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)
        return np.asarray(cv2.dilate(real.astype(np.uint8), disk) > 0)

    return np.asarray(grown(outer) & ~grown(inner))


def weave(base: np.ndarray | None = None) -> np.ndarray:
    """Woven cloth: a fine criss-cross of light and dark threads over the gradient."""
    ys, xs = np.mgrid[:FRAME_HEIGHT, :FRAME_WIDTH]
    threads = 14 * np.sin(xs * 2 * np.pi / 6) * np.sign(np.sin(ys * 2 * np.pi / 12))
    pixels = (scene() if base is None else base).astype(np.float32) + threads[..., None]
    return np.asarray(np.clip(pixels, 0, 255), np.uint8)


def detail(pixels: np.ndarray, where: np.ndarray) -> float:
    grey = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return float(np.abs(grey - cv2.GaussianBlur(grey, (0, 0), 1.5))[where].mean())


def seam_a(
    photo: np.ndarray, body: np.ndarray, picture: np.ndarray, **kwargs: Any
) -> LoosePaste | str:
    asked: dict[str, Any] = {
        "photo": photo,
        "body": body,
        "scene": picture,
        "start": kwargs.pop("start"),
        "too_loose": None,
        "why": "no matching points in the drawing",
        "locate": None,
        "drawing": "drawing.png",
    }
    asked.update(kwargs)
    return paste_not_lined_up.paste_not_lined_up(**asked)


# --- The best same-shape fit ---


def split_copy(
    photo: np.ndarray, product: np.ndarray, truth: np.ndarray, shift: float = 8.0
) -> np.ndarray:
    """The model's copy in three bands, the middle one slid `shift` px right and the lowest
    `shift` px left: no one fit lines it up."""
    out = drawing(photo, product, truth)
    ys = np.nonzero(cv2.warpAffine(product.astype(np.uint8), truth, FRAME) > 0)[0]
    third = (ys.max() - ys.min()) // 3
    for band, dx in ((1, shift), (2, -shift)):
        slid = truth.copy()
        slid[0, 2] += dx
        rows = slice(ys.min() + band * third, ys.max() + 1 if band == 2 else ys.min() + 2 * third)
        out[rows] = drawing(photo, product, slid)[rows]
    return out


def test_a_copy_whose_halves_moved_apart_is_pasted_at_its_best_same_shape_fit() -> None:
    photo, product = photo_with()
    body = product.astype(np.uint8) * 255
    truth = laid(photo)
    picture = split_copy(photo, product, truth)

    result = seam_a(
        photo,
        body,
        picture,
        start=truth,
        why="line-up error 3.4 px",
        too_loose=real_paste.Fit(truth, 3.4, 40),
    )

    assert isinstance(result, LoosePaste)
    assert result.found == "best same-shape fit, after: line-up error 3.4 px"
    assert result.loose.startswith(
        "the model's copy didn't line up at one same-shape fit (off by 3.4 px at one fit), so "
        f"the real product was pasted at its best fit ({result.fit.points} matching points) and "
        "the copy's leftover beside it was covered ("
    )
    assert result.loose.endswith("% of the product's area)")
    # The real print is pasted, and none of the copy's print is left beside it.
    real = warped(body, result.fit.matrix)
    beside = ring_around(real, 1, 10)
    assert np.abs(result.picture[beside].astype(float) - scene()[beside]).mean() < 6
    assert np.abs(result.picture[real].astype(float) - picture[real]).mean() > 0


def test_the_loose_paste_says_no_offset_when_nothing_was_found_first() -> None:
    photo, product = photo_with()
    body = product.astype(np.uint8) * 255
    truth = laid(photo)

    result = seam_a(photo, body, split_copy(photo, product, truth), start=truth)

    assert isinstance(result, LoosePaste)
    assert result.found == "best same-shape fit, after: no matching points in the drawing"
    assert result.loose.startswith("the model's copy didn't line up at one same-shape fit, so ")


def test_loose_fit_keeps_the_fit_on_the_most_points() -> None:
    photo, product = photo_with()
    body = product.astype(np.uint8) * 255
    truth = moved(laid(photo), 200, 600, 0.8)
    picture = drawing(photo, product, truth)

    fit = loose_fit(photo, body, picture, laid(photo), None)

    assert fit is not None and fit.points >= 8
    assert np.allclose(fit.matrix, truth, atol=2.0)


def test_loose_fit_finds_nothing_on_a_plain_drawing() -> None:
    photo, product = photo_with()
    assert loose_fit(photo, product.astype(np.uint8) * 255, scene(), laid(photo), None) is None


# --- A fit that is no fit ---


def test_a_tiny_chance_fit_is_dropped_with_its_size() -> None:
    photo, product = photo_with()
    body = product.astype(np.uint8) * 255
    start = laid(photo)
    tiny = moved(start, 0, 0, 0.02)

    assert (
        loose_insane(photo, body, scene(), start, real_paste.Fit(tiny, 0.1, 9))
        == "was 0.02 of the laid size"
    )


def test_a_fit_leaving_20_px_of_copy_past_it_is_dropped() -> None:
    photo, body = flat_photo("square")
    fit = at_scale(0.4, 540, 960)
    picture = drawn(photo, body, fit)
    left, top, right, bottom = real_paste.box_in_frame(body, fit)
    picture[top:bottom, right : right + 20] = RED

    reason = loose_insane(photo, body, picture, fit, real_paste.Fit(fit, 1.0, 20))

    assert reason in {f"left the copy reaching {past} px past it" for past in (20, 21)}


def test_a_sane_fit_gives_no_reason() -> None:
    photo, body = flat_photo("square")
    fit = at_scale(0.4, 540, 960)
    picture = drawn(photo, body, fit)

    assert loose_insane(photo, body, picture, fit, real_paste.Fit(fit, 1.0, 20)) == ""
    assert copy_past(photo, body, picture, fit)[0] <= 3


def test_an_insane_best_fit_is_said_and_the_outline_is_tried_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, body = flat_photo("shield")
    start = at_scale(1.0, 540, 700)
    picture = drawn(photo, body, at_scale(0.7, 300, 1400))
    tiny = real_paste.Fit(moved(start, 0, 0, 0.02), 0.5, 9)
    monkeypatch.setattr(paste_not_lined_up, "loose_fit", lambda *_: tiny)

    result = seam_a(photo, body, picture, start=start, why="line-up error 9.0 px")

    assert isinstance(result, LoosePaste)
    assert result.found == (
        "by its outline, after: line-up error 9.0 px; the best same-shape fit was 0.02 of the "
        "laid size"
    )


def test_an_insane_best_fit_and_no_outline_fit_give_both_reasons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, body = flat_photo("shield")
    start = at_scale(1.0, 540, 700)
    tiny = real_paste.Fit(moved(start, 0, 0, 0.02), 0.5, 9)
    monkeypatch.setattr(paste_not_lined_up, "loose_fit", lambda *_: tiny)

    result = seam_a(photo, body, scene(), start=start)

    assert isinstance(result, str)
    assert result.startswith("the best same-shape fit was 0.02 of the laid size; by shape, ")


# --- Pasting at a loose fit and covering the leftover ---


def disk_copy(base: np.ndarray, radius: int) -> np.ndarray:
    """The model's copy of the disk product (laid at the frame's middle) at `radius`."""
    picture = base.copy()
    cv2.circle(picture, MIDDLE, radius, RED, -1)
    return picture


MIDDLE = (540, 960)
DISK = at_scale(1.0, *MIDDLE, size=100)  # the disk product of a 100 px photo, 80 px across


def test_a_thick_leftover_over_half_the_product_is_refused() -> None:
    photo, body = flat_photo("disk", size=100)

    out, share = paste_anyway(photo, body, disk_copy(scene(), 49), DISK)  # 9 px wider all round

    assert out is None and share > 0.5


def test_a_thin_rim_over_half_the_product_is_covered() -> None:
    photo, body = flat_photo("disk", size=100)
    fit = at_scale(0.2, *MIDDLE, size=100)  # a disk 16 px across
    picture = disk_copy(scene(), 10)  # the copy 2 px wider all round

    out, share = paste_anyway(photo, body, picture, fit)

    assert out is not None and share > 0.5
    beside = ring_around(warped(body, fit), 1, 4)
    assert np.abs(out[beside].astype(float) - scene()[beside]).mean() < 10


def test_a_chain_leading_out_of_reach_and_specks_apart_are_left() -> None:
    photo, body = flat_photo("disk", size=100)
    picture = disk_copy(scene(), 43)
    picture[1000:1300, 539:542] = RED  # a chain running down out of reach
    specks = [(905, 590), (1010, 485)]  # dots near the product, apart from it
    for y, x in specks:
        picture[y : y + 2, x : x + 2] = RED

    out, _ = paste_anyway(photo, body, picture, DISK)

    assert out is not None
    assert np.array_equal(out[1100:1300, 539:542], picture[1100:1300, 539:542])
    for y, x in specks:
        assert np.array_equal(out[y : y + 2, x : x + 2], picture[y : y + 2, x : x + 2])


def test_a_weave_is_textured_and_a_smooth_gradient_is_not() -> None:
    hole = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.uint8)
    hole[900:1000, 500:600] = 1
    keep_off = np.zeros_like(hole)
    keep_off[920:980, 520:580] = 1

    assert textured(weave(), hole, keep_off)
    assert not textured(scene(), hole, keep_off)


def bulging(base: np.ndarray) -> np.ndarray:
    """The disk's copy 3 px wider, with a bulge 8 px past it on the right."""
    picture = disk_copy(base, 43)
    cv2.rectangle(picture, (575, 945), (588, 975), RED, -1)
    return picture


def test_on_a_weave_the_cover_leaves_no_flat_patch() -> None:
    photo, body = flat_photo("disk", size=100)
    cloth = weave()
    picture = bulging(cloth)

    out, share = paste_anyway(photo, body, picture, DISK)

    assert out is not None and share > 0
    real = warped(body, DISK)
    covered = ring_around(real, 2, 8) & (np.abs(picture.astype(int) - cloth).sum(axis=2) > 0)
    assert covered.sum() > 100
    surface = ring_around(real, 12, 20)
    assert detail(out, covered) > 0.6 * detail(cloth, surface)


def test_on_a_smooth_surface_the_cover_leaves_no_hard_edge() -> None:
    photo, body = flat_photo("disk", size=100)

    out, _ = paste_anyway(photo, body, bulging(scene()), DISK)

    assert out is not None
    around = ring_around(warped(body, DISK), 2, 14)
    assert np.abs(out[around].astype(float) - scene()[around]).max() < 25


# --- Lined up by the outline, and inside the finder's box ---


def test_a_flat_shape_drawn_smaller_across_the_frame_is_found_by_its_outline() -> None:
    photo, body = flat_photo("shield")
    start = at_scale(1.0, 540, 700)
    truth = at_scale(0.7, 300, 1400)
    picture = drawn(photo, body, truth)

    result = seam_a(photo, body, picture, start=start)

    assert isinstance(result, LoosePaste)
    assert result.found == "by its outline, after: no matching points in the drawing"
    assert result.loose.startswith("too few matching points, so it was lined up by its outline (")
    assert " px off the drawing's edges); the real product was pasted there and the copy's" in (
        result.loose
    )
    assert lands_on(body, result.fit.matrix, truth)
    assert result.fit.points > 0 and result.fit.error <= 1.0


def tiny_copy() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    photo, body = flat_photo("shield")
    start = at_scale(1.0, 540, 700)
    truth = at_scale(0.2, 250, 1500)
    return photo, body, start, truth, drawn(photo, body, truth)


def box_of(body: np.ndarray, matrix: np.ndarray) -> Box:
    left, top, right, bottom = real_paste.box_in_frame(body, matrix)
    return Box(
        left=left / FRAME_WIDTH,
        top=top / FRAME_HEIGHT,
        right=right / FRAME_WIDTH,
        bottom=bottom / FRAME_HEIGHT,
    )


def test_a_flat_shape_drawn_at_a_fifth_is_found_only_inside_the_finders_box() -> None:
    photo, body, start, truth, picture = tiny_copy()
    assert isinstance(shape_fit(photo, body, picture, start), str)
    asked: list[str] = []

    def finder(key: str) -> Box:
        asked.append(key)
        return box_of(body, truth)

    result = seam_a(photo, body, picture, start=start, locate=finder, drawing="d.png")

    assert asked == ["d.png"]
    assert isinstance(result, LoosePaste)
    assert result.found == (
        "by its outline inside the box where the copy finder saw it, after: no matching points "
        "in the drawing"
    )
    assert result.loose.startswith(
        "too few matching points, so it was lined up by its outline inside the box where a "
        "vision check saw the model's copy ("
    )
    assert lands_on(body, result.fit.matrix, truth)


@pytest.mark.parametrize(
    ("finder", "said"),
    [
        (Recorder(RuntimeError("down")), "; the copy finder failed (RuntimeError)"),
        (Recorder(None), "; the copy finder saw no copy"),
    ],
)
def test_a_finder_that_raises_or_sees_nothing_gives_the_reason(finder: Recorder, said: str) -> None:
    photo, body, start, _, picture = tiny_copy()

    result = seam_a(photo, body, picture, start=start, locate=finder)

    assert isinstance(result, str) and result.endswith(said)
    assert result.startswith("by shape, the closest outline was ") or result.startswith(
        "no copy of its shape found"
    )


def test_with_no_finder_the_outline_reason_is_given() -> None:
    photo, body, start, _, picture = tiny_copy()

    result = shape_or_boxed_fit(photo, body, picture, start, None, "d.png")

    assert isinstance(result, str) and "copy finder" not in result


def test_a_fit_only_inside_a_bigger_copy_is_refused() -> None:
    photo, body = flat_photo("disk")
    start = at_scale(0.4, 540, 960)
    picture = scene()
    # The model's copy: the disk with a darker line round it, and a same-colour bulge below it
    # reaching 40 px past it, so the disk's outline fits the line inside a bigger copy.
    cv2.circle(picture, (540, 960), 48, RED, -1)
    cv2.rectangle(picture, (510, 990), (570, 1048), RED, -1)
    cv2.circle(picture, (540, 960), 48, (30, 30, 150), 2)

    result = shape_fit(photo, body, picture, start)

    assert isinstance(result, str)
    assert result.startswith("its outline fitted only inside a bigger copy (")
    assert result.endswith(" px of the copy past it), and no fit covered the whole copy")


def test_a_fit_inside_a_bigger_copy_of_the_same_shape_is_refitted_to_the_whole_copy() -> None:
    photo, body = flat_photo("shield")
    # The model's copy drawn at 0.9 in a lighter red, with a shield at 0.7 inside it: the
    # outline first fits the inner shield, then again the whole copy.
    whole, inner = at_scale(0.9, 300, 1400), at_scale(0.7, 300, 1400)
    picture = scene()
    lighter = photo.copy()
    lighter[body > 0] = (60, 60, 230)
    picture = drawn(photo, body, inner, drawn(lighter, body, whole, picture))

    result = shape_fit(photo, body, picture, at_scale(1.0, 540, 700))

    assert not isinstance(result, str)
    assert lands_on(body, result.matrix, whole)


def turned_at(scale: float, turn: float, x: float, y: float, size: int = 300) -> np.ndarray:
    """Photo pixels to frame pixels: the photo's middle at (x, y), turned `turn` degrees."""
    angle = np.deg2rad(turn)
    turned = floats([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]) * scale
    shift = floats([x, y]) - turned @ floats([size / 2, size / 2])
    return floats(np.hstack([turned, shift[:, None]]))


def test_a_product_laid_turned_is_found_by_its_outline_at_that_turn() -> None:
    photo, body = flat_photo("shield")
    truth = turned_at(0.7, 20, 300, 1400)

    result = shape_fit(photo, body, drawn(photo, body, truth), turned_at(1.0, 20, 540, 700))

    assert not isinstance(result, str) and lands_on(body, result.matrix, truth)


def test_a_product_laid_on_its_side_is_found_in_the_finders_box_at_that_turn() -> None:
    photo, body = flat_photo("shield")
    truth = turned_at(0.7, 90, 300, 1400)

    result = shape_or_boxed_fit(
        photo,
        body,
        drawn(photo, body, truth),
        turned_at(1.0, 90, 540, 700),
        lambda _key: box_of(body, truth),
        "d.png",
    )

    assert not isinstance(result, str)
    fit, how = result
    assert how == "by its outline inside the box where the copy finder saw it"
    assert lands_on(body, fit.matrix, truth)


def test_an_outline_fit_with_too_much_leftover_round_it_gives_the_reason() -> None:
    photo, body = flat_photo("shield")
    truth = at_scale(0.7, 300, 1400)
    picture = scene()
    # A thick band of the copy's colour a little apart from the copy, all round it.
    picture[ring_around(warped(body, truth), 3, 17)] = RED
    picture = drawn(photo, body, truth, picture)

    result = seam_a(photo, body, picture, start=at_scale(1.0, 540, 700))

    assert isinstance(result, str)
    assert result.startswith("the copy's leftover beside the real product would be ")
    assert result.endswith("% of its area and thicker than a thin rim, too much to cover")


def small_cloth(side: int) -> np.ndarray:
    ys, xs = np.mgrid[:side, :side]
    threads = 14 * np.sin(xs * 2 * np.pi / 6) * np.sign(np.sin(ys * 2 * np.pi / 12))
    return np.asarray(
        np.clip(140 + threads[..., None] + np.zeros((side, side, 3)), 0, 255), np.uint8
    )


def test_a_textured_cover_with_no_clean_patch_near_gives_no_picture() -> None:
    photo, body = flat_photo("disk", size=100)
    # A 100 px picture the product fills: no patch of cloth beside it is free to copy from.
    cloth = small_cloth(100)
    picture = cloth.copy()
    cv2.circle(picture, (50, 50), 43, RED, -1)
    cv2.rectangle(picture, (85, 35), (98, 65), RED, -1)

    fit = at_scale(1.0, 50, 50, size=100)
    smooth = np.full_like(cloth, 140)
    smooth[np.any(picture != cloth, axis=2)] = RED

    out, share = paste_anyway(photo, body, picture, fit)

    assert out is None and 0 < share <= 0.5
    # On a smooth surface the same leftover is filled from around it.
    assert paste_anyway(photo, body, smooth, fit)[0] is not None


# --- Through the flow ---


def test_through_make_a_stretched_copy_is_pasted_and_the_flow_gets_its_paste_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jobs import paste_size

    photo, product = photo_with()
    stretched = laid(photo)
    middle = stretched[1, 1] * photo.shape[0] / 2 + stretched[1, 2]
    stretched[1, 1] *= 1.12  # 12% taller than wide: no single shift and size fits it
    stretched[1, 2] = middle - stretched[1, 1] * photo.shape[0] / 2
    drawn_by(monkeypatch, drawing(photo, product, stretched))
    sizing = Recorder(paste_size.Unchanged())
    monkeypatch.setattr(paste_size, "to_true_size", sizing)

    result = made(photo)

    assert result.lined_up
    assert result.found.startswith("best same-shape fit, after: ")
    assert result.loose.startswith("the model's copy didn't line up at one same-shape fit")
    assert result.drawn_share == 0.0
    (asked,) = sizing.calls
    again = asked["paste_again"](scene(), asked["matrix"])
    assert again is not None and not np.array_equal(again, scene())


def test_through_make_a_tiny_copy_is_found_in_the_finders_box(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, body, _, _, _ = tiny_copy()
    start = laid(photo)
    truth = moved(start, -250, 700, 0.2)
    drawn_by(monkeypatch, drawn(photo, body, truth))

    result = made(photo, locate=lambda _key: box_of(body, truth))

    assert result.lined_up
    assert result.found.startswith("by its outline inside the box where the copy finder saw it")


def test_through_make_a_finder_that_raises_keeps_the_drawing_with_the_reasons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, body, _, _, _ = tiny_copy()
    truth = moved(laid(photo), -250, 700, 0.2)
    picture = drawn(photo, body, truth)
    drawn_by(monkeypatch, picture)

    result = made(photo, locate=Recorder(RuntimeError("down")))

    assert not result.lined_up
    # Seam A's reason, then the stand-in's (seam S asks the same finder).
    assert result.note.endswith(
        "; the copy finder failed (RuntimeError); the finder failed (RuntimeError)"
    )
    assert np.array_equal(opened(result.file), picture)


# --- an outline fit on a part of the copy (spec #1688 part 7.3) ---


def on_a_part(box_share: float, fit_share: float, laid: float = 1.0) -> str:
    """Why a fit `fit_share` of the laid size inside a finder's box `box_share` of it is
    refused, for a body 100 px long laid `laid` frame pixels per photo pixel."""
    body = np.zeros((200, 200), np.uint8)
    body[50:150, 60:140] = 255
    side = box_share * 100 * laid
    box = Box(
        left=0.1, top=0.1, right=0.1 + side / FRAME_WIDTH, bottom=0.1 + side / 2 / FRAME_HEIGHT
    )
    start = floats([[laid, 0, 10], [0, laid, 20]])
    fit = real_paste.Fit(floats([[fit_share * laid, 0, 0], [0, fit_share * laid, 0]]), 0.7, 0)
    return paste_not_lined_up.on_a_part(body, scene(), box, start, fit)


def test_an_outline_fit_far_smaller_than_a_box_that_agrees_with_the_laid_size_is_refused() -> None:
    assert on_a_part(0.8, 0.44) == (
        "the outline fit in the copy finder's box was 0.44 of the laid size while the box was "
        "0.80 of it, so it sat on a part of the copy"
    )


@pytest.mark.parametrize(("box_share", "fit_share"), [(0.25, 0.13), (1.6, 1.0), (0.8, 0.9)])
def test_an_outline_fit_that_agrees_with_its_box_is_kept(
    box_share: float, fit_share: float
) -> None:
    assert on_a_part(box_share, fit_share) == ""


def test_nothing_laid_skips_the_rule() -> None:
    assert on_a_part(0.8, 0.44, laid=0.0) == ""
