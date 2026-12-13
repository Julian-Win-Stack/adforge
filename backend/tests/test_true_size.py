"""The smooth resize around a product (spec #1640 part 5.5, 5.6, 5.8 step 7, 5.9): how near
is near enough, the smallest a product is shrunk to, where a strand meets the body, the ring,
the warp, the warp of a boxed product and what is said. Pure picture functions, synthetic
pictures."""

import ast
from pathlib import Path

import cv2
import numpy as np
import pytest

from jobs import true_size

WIDTH, HEIGHT = 400, 600
LIGHT = (225, 215, 205)
DARK = (40, 30, 20)


def canvas() -> np.ndarray:
    return np.full((HEIGHT, WIDTH, 3), LIGHT, np.uint8)


def disc_with_line(centre: tuple[int, int], radius: int) -> np.ndarray:
    """A dark disc (the product) with a thin line leading up from it (its chain)."""
    picture = canvas()
    cx, cy = centre
    cv2.line(picture, (cx, 0), (cx, cy - radius), DARK, 3)
    cv2.circle(picture, (cx, cy), radius, DARK, -1)
    return picture


def disc_box(centre: tuple[int, int], radius: int) -> tuple[float, float, float, float]:
    cx, cy = centre
    return (cx - radius, cy - radius, cx + radius, cy + radius)


def widest(picture: np.ndarray) -> int:
    """The disc's width: the most dark pixels in one row below the line leading up to it
    (the line is 3 px wide, the disc much wider)."""
    dark = picture.mean(axis=2) < (DARK[0] + LIGHT[0]) / 2
    return int(dark.sum(axis=1).max())


@pytest.mark.parametrize(
    ("goal", "by_person", "rough", "left_alone"),
    [
        (1.09, False, False, True),
        (0.91, False, False, True),
        (1.11, False, False, False),
        (0.89, False, False, False),
        (1.14, True, False, True),
        (0.86, True, False, True),
        (1.16, True, False, False),
        (0.84, True, False, False),
        (1.29, True, True, True),
        (1 / 1.29, True, True, True),
        (1.31, True, True, False),
        (1 / 1.31, True, True, False),
    ],
)
def test_near_enough_by_frame_person_and_thumbnail(
    goal: float, by_person: bool, rough: bool, left_alone: bool
) -> None:
    assert true_size.near_enough(goal, by_person=by_person, rough=rough) is left_alone


@pytest.mark.parametrize(
    ("now", "true", "brought_to"),
    [
        (100.0, 50.0, 50.0),
        (100.0, 14.0, 14.0),
        (100.0, 10.0, 14.0),
        (12.0, 5.0, 12.0),
        (5.0, 10.0, 10.0),
        (40.0, 60.0, 60.0),
    ],
)
def test_a_product_is_never_shrunk_below_fourteen_pixels(
    now: float, true: float, brought_to: float
) -> None:
    assert true_size.floored(now, true) == brought_to


def _body_and_soft(strand: bool, fuzz: bool = False) -> tuple[np.ndarray, np.ndarray]:
    body = np.zeros((200, 200), np.uint8)
    cv2.circle(body, (100, 120), 30, 255, -1)
    soft = body.copy()
    if strand:
        cv2.line(soft, (100, 10), (100, 90), 255, 3)
    if fuzz:
        cv2.circle(soft, (131, 120), 3, 255, -1)
    return soft, body


def test_the_strand_anchor_is_where_the_chain_meets_the_body() -> None:
    soft, body = _body_and_soft(strand=True)

    x, y = true_size.strand_anchor(soft, body)

    assert abs(x - 100) <= 2
    assert abs(y - 90) <= 3


def test_without_a_strand_the_anchor_is_the_body_box_middle() -> None:
    soft, body = _body_and_soft(strand=False, fuzz=True)

    x, y = true_size.strand_anchor(soft, body)

    assert (x, y) == pytest.approx((100.5, 120.5))


def test_the_ring_stretch_is_none_at_scale_one_and_eases_as_the_ring_widens() -> None:
    assert true_size.ring_stretch(1.0, 40, 80) == pytest.approx(1.0, abs=0.01)
    assert true_size.ring_stretch(0.7, 40, 48) > true_size.WARP_MOST_STRETCH
    assert true_size.ring_stretch(0.7, 40, 160) <= true_size.WARP_MOST_STRETCH


def test_the_edge_free_radius_finds_a_straight_edge_and_ignores_a_thin_line() -> None:
    picture = disc_with_line((200, 300), 30)
    assert true_size.edge_free_radius(picture, (200.0, 300.0), 45) == float("inf")

    picture[380:] = DARK
    radius = true_size.edge_free_radius(picture, (200.0, 300.0), 45)

    assert 70 <= radius <= 85


def test_a_disc_shrunk_to_point_seven_is_point_seven_its_size_and_far_pixels_stay() -> None:
    centre, radius = (200, 300), 30
    picture = disc_with_line(centre, radius)
    box = disc_box(centre, radius)

    result = true_size.warp_box(picture, box, 0.7)

    assert not isinstance(result, str)
    warped, warp = result
    cx, cy, scale, inner, outer = warp
    assert scale == 0.7
    assert (cx, cy) == (200.0, 270.0)
    assert inner == pytest.approx(1.3 * np.hypot(30, 60), abs=0.1)
    assert widest(warped) / widest(picture) == pytest.approx(0.7, abs=0.03)
    ys, xs = np.mgrid[0:HEIGHT, 0:WIDTH]
    beyond = np.hypot(xs - cx, ys - cy) > outer
    assert np.array_equal(warped[beyond], picture[beyond])
    assert np.array_equal(warped[0], picture[0])
    assert np.array_equal(warped[-1], picture[-1])
    assert np.array_equal(warped[:, 0], picture[:, 0])
    assert np.array_equal(warped[:, -1], picture[:, -1])


def test_warp_about_moves_nothing_beyond_its_outer_radius() -> None:
    picture = disc_with_line((200, 300), 30)
    noise = np.random.default_rng(1).integers(0, 128, picture.shape, np.uint8)
    picture = picture // 2 + noise

    warped = true_size.warp_about(picture, (200.0, 300.0), 0.7, 40.0, 120.0)

    ys, xs = np.mgrid[0:HEIGHT, 0:WIDTH]
    beyond = np.hypot(xs - 200, ys - 300) > 120
    assert np.array_equal(warped[beyond], picture[beyond])
    assert not np.array_equal(warped, picture)


def test_a_strong_straight_edge_near_the_product_would_bend() -> None:
    # The edge is past the disc that is scaled round either centre, and nearer than the ring
    # a shrink to 0.7 needs round either.
    picture = disc_with_line((200, 300), 30)
    picture[370:] = DARK

    result = true_size.warp_box(picture, disc_box((200, 300), 30), 0.7)

    assert isinstance(result, str)
    assert result.startswith("an edge ")
    assert " px away would bend" in result


def test_a_product_near_the_border_would_bend_the_border() -> None:
    picture = disc_with_line((45, 300), 30)

    result = true_size.warp_box(picture, disc_box((45, 300), 30), 0.7)

    assert result == (
        "the picture's border 45 px away would bend; the picture's border 45 px away would bend"
    )


def test_a_goal_of_point_four_is_clamped_to_point_six_and_the_rest_is_told() -> None:
    picture = disc_with_line((200, 300), 30)

    result = true_size.warp_box(picture, disc_box((200, 300), 30), 0.4)

    assert not isinstance(result, str)
    assert result[1][2] == 0.6
    assert true_size.resized_line(1 / 0.4, 0.4 / 0.6, "").endswith(
        "; it is still 1.50 times its true size, as far as a resize goes cleanly"
    )


def test_warp_box_falls_back_to_the_box_middle_when_its_top_middle_has_no_ring() -> None:
    # A wide, short product 140 px from the left border: round its top middle the scaled disc
    # reaches its far bottom corners and a shrink to 0.7 needs a ring about 151 px wide, more
    # than the border allows; round its middle the disc is smaller and the ring about 126 px.
    picture = canvas()
    left, top, right, bottom = 90, 290, 190, 310
    cv2.rectangle(picture, (left, top), (right, bottom), DARK, -1)

    result = true_size.warp_box(picture, (left, top, right, bottom), 0.7)

    assert not isinstance(result, str)
    cx, cy, _scale, inner, _outer = result[1]
    assert (cx, cy) == (140.0, 300.0)
    assert inner == pytest.approx(1.15 * np.hypot(50, 10), abs=0.1)


def test_warp_ring_tries_centres_in_order_and_joins_the_reasons() -> None:
    picture = disc_with_line((200, 300), 30)
    points = np.array([[170, 270], [230, 270], [170, 330], [230, 330]], np.float32)

    ring = true_size.warp_ring(
        picture,
        [(np.array([200, 10], np.float32), 1.3), (np.array([200, 300], np.float32), 1.15)],
        points,
        0.7,
    )

    assert not isinstance(ring, str)
    assert ring[:2] == (200.0, 300.0)


def test_the_resized_sentence_word_for_word() -> None:
    beside = true_size.beside_person(rough=False)

    assert beside == " next to the person as drawn"
    assert true_size.beside_person(rough=True) == (
        " next to the person as drawn, measured by their thumbnail"
    )
    assert true_size.resized_line(1.5, 1.01, beside) == (
        "the model drew the product 1.50 times its true size next to the person as drawn, "
        "so code resized the picture around it smoothly, with its chain, shadow and light"
    )
    assert true_size.resized_line(2.5, 0.4 / 0.6, "") == (
        "the model drew the product 2.50 times its true size, so code resized the picture "
        "around it smoothly, with its chain, shadow and light; it is still 1.50 times its "
        "true size, as far as a resize goes cleanly"
    )


def test_the_cannot_sentences_word_for_word() -> None:
    why = "an edge 80 px away would bend"

    assert true_size.cannot_line(1.4, why, " next to the person as drawn") == (
        "the product is drawn about 1.40 times its real size next to the person as drawn; "
        "code can't resize it here without bending what is drawn close to it "
        "(an edge 80 px away would bend), so it stays as drawn"
    )
    assert true_size.grow_back_line(0.7, why) == (
        "the product is drawn at about 0.70 of its real size against the people and things "
        "around it; code can't correct that here without bending what is drawn close to it "
        "(an edge 80 px away would bend), and a redraw comes out about the same size, so it "
        "stays as drawn"
    )


def test_the_module_imports_nothing_from_the_paste_flow() -> None:
    source = Path(true_size.__file__).read_text()
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported |= {alias.name for alias in node.names}

    assert imported <= {
        "__future__",
        "annotations",
        "collections.abc",
        "Sequence",
        "cv2",
        "numpy",
        "numpy.typing",
    }
