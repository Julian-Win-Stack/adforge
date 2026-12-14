"""Every separate thing of a fitted shop photo is pasted again after an edit, not only the
biggest (spec #1688 part 10.2): the pieces of the cut-out are joined into one body."""

import cv2
import numpy as np

from agents.scene_agent.real_product_again import _every_thing, _things_may_move, things
from jobs import product_cut_out

HEIGHT, WIDTH = 400, 600


def soft_with(*boxes: tuple[int, int, int, int]) -> np.ndarray:
    """A soft cut-out mask holding one solid block for each (left, top, right, bottom)."""
    soft = np.zeros((HEIGHT, WIDTH), np.uint8)
    for left, top, right, bottom in boxes:
        soft[top:bottom, left:right] = 255
    return soft


def pieces(mask: np.ndarray) -> int:
    count, _ = cv2.connectedComponents((mask > 0).astype(np.uint8))
    return int(count) - 1


def test_one_piece_keeps_the_body_as_it_is() -> None:
    soft = soft_with((100, 100, 300, 300))
    body = product_cut_out.rigid(soft)

    assert np.array_equal(_every_thing(soft, body), body)


def test_three_pieces_of_like_size_are_all_joined_into_the_body() -> None:
    jars = ((40, 100, 160, 300), (240, 110, 360, 300), (440, 100, 560, 290))
    soft = soft_with(*jars)
    body = product_cut_out.rigid(soft)
    assert pieces(body) == 1

    joined = _every_thing(soft, body)

    assert pieces(joined) == 3
    assert set(np.unique(joined).tolist()) == {0, 255}
    for left, top, right, bottom in jars:
        assert joined[(top + bottom) // 2, (left + right) // 2] == 255


def test_a_speck_under_a_tenth_of_the_biggest_piece_is_left_out() -> None:
    soft = soft_with((40, 100, 240, 300), (400, 150, 420, 170))
    body = product_cut_out.rigid(soft)

    joined = _every_thing(soft, body)

    assert pieces(joined) == 1
    assert joined[160, 410] == 0


# --- each thing placed by itself (spec #1688 part 15.2) --------------------------------------


def body_with(*boxes: tuple[int, int, int, int]) -> np.ndarray:
    return soft_with(*boxes)


def test_a_body_of_one_piece_is_one_thing() -> None:
    body = body_with((100, 100, 300, 300))

    [thing] = things(body)

    assert np.array_equal(thing, body)


def test_three_pieces_of_like_size_are_three_things() -> None:
    jars = ((40, 100, 160, 300), (240, 110, 360, 300), (440, 100, 560, 290))

    found = things(body_with(*jars))

    assert len(found) == 3
    for thing in found:
        assert set(np.unique(thing).tolist()) == {0, 255}
        assert pieces(thing) == 1
    for left, top, right, bottom in jars:
        middle = ((top + bottom) // 2, (left + right) // 2)
        assert sum(int(thing[middle] == 255) for thing in found) == 1


def test_a_speck_under_a_tenth_of_the_biggest_piece_is_no_thing() -> None:
    found = things(body_with((40, 100, 240, 300), (400, 150, 420, 170)))

    [thing] = found
    assert thing[160, 410] == 0
    assert thing[200, 140] == 255


def test_two_pieces_that_touch_are_one_thing() -> None:
    [thing] = things(body_with((40, 100, 240, 300), (240, 120, 400, 280)))

    assert thing[200, 140] == 255 and thing[200, 300] == 255


def test_only_a_fitted_photo_with_no_true_size_and_no_people_has_its_things_placed_alone() -> None:
    assert _things_may_move({"how": "cropped"})
    assert _things_may_move({"how": "extended", "true_scale": None, "in_scene": False})
    assert not _things_may_move({"how": "cropped", "true_scale": 0.42})
    assert not _things_may_move({"how": "cropped", "in_scene": True})
    assert not _things_may_move({"how": "new_place"})
    assert not _things_may_move({})
