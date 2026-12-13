"""Seam B: a pasted product brought to its true size (spec #1640 part 5, sections 5.4 to 5.7).

Driven from the outside: `new_place.make` (a fresh paste) and `new_place.find_and_paste` (a
picture made from a pasted one) with the picture model faked by a drawing made here, and the
person measure faked as a function that answers a scale, a sentence or no person. The resize
itself is checked loosely: where the product now is, and its own print there."""

import re
from typing import Any

import cv2
import numpy as np
import pytest

from jobs import new_place, paste_over_copy, paste_size, real_paste
from jobs.body_measure import BodyScale
from jobs.true_size import (
    ABOUT_RIGHT,
    beside_person,
    cannot_line,
    grow_back_line,
    resized_line,
)

from .test_new_place import (
    Recorder,
    drawing,
    drawn_by,
    floats,
    middle_of,
    moved,
    opened,
    own_pixels,
    photo_with,
    saved,
    scene,
)

# Laid at this share of the frame's width the box product (320 photo px at its longest) is
# about 173 px long: small enough to resize well inside the frame.
SHARE = 0.3
CENTRE_Y = 50
PLACE = "a sunny street, a woman in a linen dress"
MM = 20.0
SIZE_EMPTY = 10
LONGEST = 320  # the box product's longest side in photo pixels (`photo_with`)


def laid_at(photo: np.ndarray, centre_y: int = CENTRE_Y) -> np.ndarray:
    height, width = photo.shape[:2]
    placed = new_place.placement((width, height), SHARE, centre_y)
    return floats([[placed.width / width, 0, placed.left], [0, placed.height / height, placed.top]])


def scale(matrix: Any) -> float:
    return real_paste.scale_of(floats(matrix))


def person_at(true_scale: float) -> BodyScale:
    """A person drawn at the scale that makes `true_scale` (photo to frame) the product's true
    size."""
    per_cm = true_scale * LONGEST / (MM / 10)
    return BodyScale(per_cm, {"neck": per_cm}, "median", "adult")


def fresh(
    monkeypatch: pytest.MonkeyPatch,
    *,
    drawn: float = 1.0,
    measure: Any = None,
    true_size: bool = True,
    centre_y: int = CENTRE_Y,
    mm: float | None = MM,
) -> tuple[new_place.NewPlace, np.ndarray, np.ndarray, np.ndarray, Measure]:
    """A fresh paste of the box product, its copy drawn `drawn` times the laid size where it was
    laid, the person measured by `measure` (an answer, or a function of the picture's key)."""
    photo, product = photo_with()
    start = laid_at(photo, centre_y)
    drawn_by(monkeypatch, drawing(photo, product, moved(start, 0, 0, drawn)))
    measured = Measure(measure)
    result = new_place.make(
        None,
        saved(photo),
        PLACE,
        SHARE,
        centre_y,
        no_people=False,
        true_size=true_size,
        measure_person=measured,
        mm=mm,
    )
    return result, photo, product, start, measured


class Measure:
    """A fake person measure: records the picture keys it was given and answers `answer`, or
    what `answer` gives for the key when it is a function."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.keys: list[str] = []

    def __call__(self, key: str) -> Any:
        self.keys.append(key)
        return self.answer(key) if callable(self.answer) else self.answer


def holds_its_own_print(result: new_place.NewPlace, photo: np.ndarray, product: np.ndarray) -> bool:
    """The real product's own print sits where the record says it was pasted (both softened a
    little: a shrunk print is resampled by the resize)."""
    matrix = floats(result.matrix)
    rows, columns = middle_of(product, matrix, margin=20)
    pasted = cv2.GaussianBlur(opened(result.file), (0, 0), 1.5)[rows, columns]
    own = cv2.GaussianBlur(own_pixels(photo, matrix), (0, 0), 1.5)[rows, columns]
    return bool(np.abs(pasted.astype(np.float32) - own).mean() < 8)


def done_line(result: new_place.NewPlace, true: float, beside: str) -> str:
    """What a resize says, from where the copy was (before the warp) and its true scale."""
    assert result.warp is not None
    done = result.warp[2]
    found = scale(result.matrix) / done
    return resized_line(found / true, (true / found) / done, beside)


def reason_in(said: str) -> str:
    """The reason in brackets in a "can't" sentence."""
    found = re.search(r"\(([^()]*)\)", said)
    assert found is not None
    return found.group(1)


# --- 5.4: the size decision in a fresh paste ---


def test_a_product_drawn_too_big_next_to_the_person_is_shrunk_to_their_true_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = photo_with()
    true = 0.7 * scale(laid_at(photo))
    result, photo, product, start, measured = fresh(monkeypatch, measure=person_at(true))

    assert result.lined_up and result.warp is not None
    assert scale(result.matrix) == pytest.approx(true, rel=0.03)
    assert result.true_scale == pytest.approx(true)
    assert result.pasted_scale == pytest.approx(0.7, rel=0.03)
    assert result.sized == done_line(result, true, beside_person(rough=False))
    assert holds_its_own_print(result, photo, product)
    assert len(measured.keys) == 1
    assert result.person is not None
    assert set(result.person) == {"measure", "true_px", "s_asked", "s_done"}
    assert result.person["s_asked"] == pytest.approx(0.7, abs=0.01)
    assert result.person["s_done"] == pytest.approx(0.7, abs=0.01)
    assert result.person["true_px"] == pytest.approx(true * LONGEST, abs=0.2)


def test_the_person_is_measured_on_the_pasted_picture(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[np.ndarray] = []

    def measure(key: str) -> None:
        seen.append(opened(key))
        return None

    photo, _ = photo_with()
    result, photo, product, start, _ = fresh(monkeypatch, measure=measure)

    (picture,) = seen
    assert picture.shape[:2] == (1920, 1080)
    rows, columns = middle_of(product, start, margin=20)
    own = own_pixels(photo, start)[rows, columns].astype(np.float32)
    assert np.abs(picture[rows, columns].astype(np.float32) - own).mean() < 12


def test_a_product_drawn_too_small_next_to_the_person_grows_with_the_frames_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = photo_with()
    true = 1.3 * scale(laid_at(photo))
    result, photo, product, _, _ = fresh(monkeypatch, measure=person_at(true))

    assert result.warp is not None and result.warp[2] == pytest.approx(1.3, abs=0.01)
    assert scale(result.matrix) == pytest.approx(true, rel=0.03)
    assert result.true_scale == pytest.approx(true)
    # Grown back to the person's size: said with the frame's words.
    assert result.sized == done_line(result, true, "")
    # Grown: the scene was resized first and the real product pasted after, so it is sharp.
    assert holds_its_own_print(result, photo, product)


def test_a_person_who_cant_be_measured_leaves_it_as_drawn_and_says_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    why = "no part of the person could be measured"
    result, *_ = fresh(monkeypatch, drawn=1.4, measure=why)

    assert result.lined_up and result.warp is None
    assert result.sized == ""
    assert result.true_scale is None
    assert result.person == {"measure": why, "s_done": 1.0}
    assert result.pasted_scale == pytest.approx(1.4, rel=0.03)


def test_with_no_person_a_copy_drawn_1_4_times_is_shrunk_by_the_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, photo, product, start, _ = fresh(monkeypatch, drawn=1.4, measure=None)

    assert result.warp is not None and result.warp[2] == pytest.approx(1 / 1.4, abs=0.02)
    assert scale(result.matrix) == pytest.approx(scale(start), rel=0.03)
    assert result.true_scale == pytest.approx(scale(start))
    assert result.person is None
    assert result.sized == done_line(result, scale(start), "")
    assert holds_its_own_print(result, photo, product)


def test_about_right_next_to_the_person_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, _ = photo_with()
    # Measured 10% smaller than drawn: within the person's 15%.
    result, *_ = fresh(monkeypatch, measure=person_at(0.9 * scale(laid_at(photo))))

    assert result.warp is None
    assert result.sized == ABOUT_RIGHT
    assert result.true_scale is None
    assert result.person is not None and result.person["s_done"] == 1.0


def thumbnail_at(true_scale: float) -> BodyScale:
    """A person measured by their thumbnail alone (rough)."""
    per_cm = true_scale * LONGEST / (MM / 10)
    return BodyScale(per_cm, {"thumbnail": per_cm}, "thumbnail", "adult")


def test_a_thumbnail_measure_leaves_a_product_within_1_3_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = photo_with()
    # Drawn 1.25 times the size the thumbnail gives: past the person's 15%, within 1.3 times.
    result, *_ = fresh(monkeypatch, measure=thumbnail_at(0.8 * scale(laid_at(photo))))

    assert result.warp is None
    assert result.sized == ABOUT_RIGHT
    assert result.person is not None and result.person["measure"]["picked"] == "thumbnail"  # type: ignore[index]


def test_a_thumbnail_measure_shrinks_a_product_drawn_too_big_and_says_how_it_was_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = photo_with()
    true = 0.7 * scale(laid_at(photo))
    result, *_ = fresh(monkeypatch, measure=thumbnail_at(true))

    assert result.warp is not None
    assert scale(result.matrix) == pytest.approx(true, rel=0.03)
    assert result.sized == done_line(result, true, beside_person(rough=True))
    assert ", measured by their thumbnail" in result.sized


def test_a_measured_person_never_lets_the_frame_shrink_it(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, _ = photo_with()
    # Laid at true size by the frame but drawn 1.4 times; the person says that is right.
    drawn = 1.4 * scale(laid_at(photo))
    result, *_ = fresh(monkeypatch, drawn=1.4, measure=person_at(drawn))

    assert result.warp is None
    assert result.sized == ABOUT_RIGHT
    assert result.pasted_scale == pytest.approx(1.4, rel=0.03)


def test_with_no_measure_and_true_size_by_the_frame_near_enough_is_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, _, _, start, measured = fresh(monkeypatch, drawn=1.05, mm=None)

    assert measured.keys == []
    assert result.warp is None and result.sized == ""
    assert result.true_scale == pytest.approx(scale(start))
    assert result.person is None


def test_not_laid_at_true_size_and_no_person_is_left_as_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, *_ = fresh(monkeypatch, drawn=1.4, measure=None, true_size=False)

    assert result.warp is None and result.sized == "" and result.true_scale is None


# --- No ring: "can't", and the stand-in asked at the true size ---


def test_no_ring_asks_the_stand_in_at_the_true_size_by_the_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stand_in = Recorder("")
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", stand_in)
    photo, _ = photo_with()
    # Laid at the very top of the frame: any ring round it would bend the picture's border.
    true = 0.7 * scale(laid_at(photo, 0))
    result, *_ = fresh(monkeypatch, measure=person_at(true), centre_y=0)

    assert result.warp is None
    why = reason_in(result.sized)
    assert why.startswith("the picture's border")
    drawn = scale(result.matrix) / true
    assert result.sized == cannot_line(drawn, why, beside_person(rough=False))
    (asked,) = stand_in.calls
    assert asked["why"] == result.sized
    assert asked["true_scale"] == pytest.approx(true)
    assert asked["by_person"] is True
    assert result.true_scale == pytest.approx(true)


def test_no_ring_for_a_grow_back_says_a_redraw_comes_out_the_same(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stand_in = Recorder("")
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", stand_in)
    photo, _ = photo_with()
    true = 1.3 * scale(laid_at(photo, 0))
    result, *_ = fresh(monkeypatch, measure=person_at(true), centre_y=0)

    drawn = scale(result.matrix) / true
    assert result.sized == grow_back_line(drawn, reason_in(result.sized))
    (asked,) = stand_in.calls
    assert asked["by_person"] is True


def test_seam_b_answers_cant_with_the_true_scale_and_whether_by_the_person() -> None:
    photo, product = photo_with()
    body = product.astype(np.uint8) * 255
    start = laid_at(photo, 0)
    picture = drawing(photo, product, start)

    sizing = paste_size.to_true_size(
        photo=photo,
        soft=body,
        body=body,
        scene=picture,
        pasted=picture,
        matrix=start,
        paste_again=lambda scene, matrix: scene,
        laid=0.7 * scale(start),
        true_size=True,
        measure_person=lambda _key: None,
        mm=MM,
        later=False,
        true_scale=None,
        drawing="drawn.png",
    )

    assert isinstance(sizing, paste_size.CannotResize)
    assert "the picture's border" in sizing.said
    assert sizing.true_scale == pytest.approx(0.7 * scale(start))
    assert sizing.by_person is False
    assert sizing.person is None


def test_a_paste_with_no_body_is_left_as_it_is() -> None:
    picture = scene()
    empty = np.zeros((SIZE_EMPTY, SIZE_EMPTY), np.uint8)
    measured = Measure(None)

    sizing = paste_size.to_true_size(
        photo=picture,
        soft=empty,
        body=empty,
        scene=picture,
        pasted=picture,
        matrix=floats([[1, 0, 0], [0, 1, 0]]),
        paste_again=lambda scene, matrix: scene,
        laid=0.5,
        true_size=True,
        measure_person=measured,
        mm=MM,
        later=False,
        true_scale=None,
        drawing="drawn.png",
    )

    assert sizing == paste_size.Unchanged(true_scale=0.5)
    assert measured.keys == []


# --- 5.6: growing goes through "how to paste again" ---


def test_a_grow_pastes_again_over_the_resized_scene() -> None:
    photo, product = photo_with()
    body = product.astype(np.uint8) * 255
    start = laid_at(photo)
    picture = drawing(photo, product, start)
    calls: list[np.ndarray] = []

    def paste_again(scene: np.ndarray, matrix: np.ndarray) -> np.ndarray:
        calls.append(matrix)
        return scene

    sizing = paste_size.to_true_size(
        photo=photo,
        soft=body,
        body=body,
        scene=scene(),
        pasted=picture,
        matrix=start,
        paste_again=paste_again,
        laid=1.3 * scale(start),
        true_size=True,
        measure_person=None,
        mm=None,
        later=False,
        true_scale=None,
        drawing="drawn.png",
    )

    assert isinstance(sizing, paste_size.Resized)
    (matrix,) = calls
    assert np.allclose(matrix, sizing.matrix)
    assert scale(matrix) == pytest.approx(1.3 * scale(start), rel=0.01)


def test_a_loose_paste_that_cant_be_pasted_again_says_its_leftover() -> None:
    photo, product = photo_with()
    body = product.astype(np.uint8) * 255
    start = laid_at(photo)
    picture = drawing(photo, product, start)

    sizing = paste_size.to_true_size(
        photo=photo,
        soft=body,
        body=body,
        scene=scene(),
        pasted=picture,
        matrix=start,
        paste_again=lambda scene, matrix: None,
        laid=1.3 * scale(start),
        true_size=True,
        measure_person=None,
        mm=None,
        later=False,
        true_scale=None,
        drawing="drawn.png",
    )

    assert isinstance(sizing, paste_size.CannotResize)
    assert sizing.said.startswith(f"the model drew the product {1 / 1.3:.2f} times its true size;")
    assert "leftover was too much to cover, so it is at the model's size" in sizing.said


# --- 5.7: a picture made from a pasted one ---


def later(
    monkeypatch: pytest.MonkeyPatch,
    *,
    drawn: float,
    measure: Any = None,
    true_scale: float | None,
    mm: float | None = MM,
) -> tuple[new_place.Repasted | str, np.ndarray, Measure, str]:
    """A source pasted where it was laid, then a new drawing whose copy is `drawn` times as big,
    pasted again with `true_scale` handed in and this picture's person measured by `measure`."""
    photo, product = photo_with()
    start = laid_at(photo)
    drawn_by(monkeypatch, drawing(photo, product, start))
    source = new_place.make(None, saved(photo), PLACE, SHARE, CENTRE_Y)
    near = floats(source.matrix)
    edited = saved(drawing(photo, product, moved(near, 0, 0, drawn)))
    measured = Measure(measure)
    again = new_place.find_and_paste(
        source.photo,
        source.body_mask,
        edited,
        near,
        name="end-picture-real.png",
        true_scale=true_scale,
        measure_person=measured,
        mm=mm,
    )
    return again, start, measured, edited


def test_a_later_pictures_own_person_sets_its_size(monkeypatch: pytest.MonkeyPatch) -> None:
    photo, _ = photo_with()
    laid = scale(laid_at(photo))
    # The camera moved: this picture's person says 0.8 of the drawn copy, whatever the source.
    again, _, measured, edited = later(
        monkeypatch, drawn=1.25, measure=person_at(laid), true_scale=2 * laid
    )

    assert isinstance(again, new_place.Repasted)
    assert len(measured.keys) == 1
    assert again.warp is not None
    assert scale(again.matrix) == pytest.approx(laid, rel=0.03)
    assert "times its true size next to the person as drawn, so code resized" in again.sized


def test_a_later_picture_is_measured_on_the_models_drawing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys: list[str] = []

    def measure(key: str) -> None:
        keys.append(key)
        return None

    photo, _ = photo_with()
    _, _, _, edited = later(monkeypatch, drawn=1.0, measure=measure, true_scale=None)

    assert keys == [edited]


def test_a_later_picture_whose_person_cant_be_measured_takes_the_sources_true_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = photo_with()
    laid = scale(laid_at(photo))
    again, *_ = later(
        monkeypatch, drawn=1.25, measure="the measure failed (Timeout)", true_scale=laid
    )

    assert isinstance(again, new_place.Repasted)
    assert scale(again.matrix) == pytest.approx(laid, rel=0.03)
    assert again.warp is not None
    found = scale(again.matrix) / again.warp[2]
    assert again.sized == resized_line(found / laid, (laid / found) / again.warp[2], "")


def test_a_later_picture_by_the_source_uses_the_frames_ten_percent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = photo_with()
    laid = scale(laid_at(photo))
    # 12% off: past the frame's 10%, so resized.
    again, *_ = later(monkeypatch, drawn=1.12, measure=None, true_scale=laid)

    assert isinstance(again, new_place.Repasted)
    assert again.warp is not None


def test_a_later_picture_by_its_person_uses_the_persons_fifteen_percent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photo, _ = photo_with()
    laid = scale(laid_at(photo))
    # 12% off by the person: within 15%, so left.
    again, *_ = later(monkeypatch, drawn=1.12, measure=person_at(laid), true_scale=None)

    assert isinstance(again, new_place.Repasted)
    assert again.warp is None and again.sized == ""


def test_a_later_picture_with_no_true_size_has_no_size_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    again, *_ = later(monkeypatch, drawn=1.4, measure=None, true_scale=None)

    assert isinstance(again, new_place.Repasted)
    assert again.warp is None and again.sized == ""


def test_a_later_picture_that_cant_be_resized_asks_the_stand_in_at_the_true_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stand_in = Recorder("")
    monkeypatch.setattr(paste_over_copy, "paste_over_copy", stand_in)
    photo, product = photo_with()
    start = laid_at(photo, 0)
    drawn_by(monkeypatch, drawing(photo, product, start))
    source = new_place.make(None, saved(photo), PLACE, SHARE, 0)
    near = floats(source.matrix)
    edited = saved(drawing(photo, product, near))

    again = new_place.find_and_paste(
        source.photo,
        source.body_mask,
        edited,
        near,
        name="end-picture-real.png",
        true_scale=0.7 * scale(near),
    )

    assert isinstance(again, new_place.Repasted)
    drawn = 1 / 0.7
    assert again.sized == cannot_line(drawn, reason_in(again.sized), "")
    (asked,) = stand_in.calls
    assert asked["true_scale"] == pytest.approx(0.7 * scale(near))
    assert asked["by_person"] is False
