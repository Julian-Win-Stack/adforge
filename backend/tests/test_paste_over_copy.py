"""The stand-in paste (spec #1640 part 4): the picture model's copy of the product is covered with
the surface around it and the shop photo's real product pasted over its place.

Pictures are synthetic: a pendant-like product (a long block with a short bail) on a strand that
splits into two arms, on a grainy skin-like surface. The picture model's copy is the same shape
drawn flat red, moved, turned and resized. The cut-out model is faked: it marks what differs
from the crop's border colour. The copy finder is a test function."""

import io
from typing import Any

import cv2
import numpy as np
import PIL.Image
import pytest

from adforge import file_store
from jobs import body_measure, new_place, notices, paste_over_copy, paste_relight
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.product_look import Box
from jobs.real_paste import scale_of

from .conftest import StandInCutOut

PHOTO = 300
WHITE = (255, 255, 255)
STRAND = (40, 40, 40)
# The copy as the picture model draws it: flat red (BGR), no print.
COPY = (30, 40, 200)
BLUE = (200, 60, 20)
# The real product's block, and its bail: the strand's single part above it.
BLOCK = (slice(120, 240), slice(120, 180))
BAIL_TOP = 90
SPLIT = (150, BAIL_TOP)
CENTRE = (150.0, 180.0)


def floats(values: object) -> np.ndarray:
    return np.asarray(values, np.float32)


def surface(height: int, width: int, seed: int = 3) -> np.ndarray:
    """Skin-like: a smooth warm gradient with fine grain."""
    ys = np.linspace(0, 1, height, dtype=np.float32)[:, None, None]
    base = floats([140, 160, 195]) * (1 - ys) + floats([120, 140, 180]) * ys
    grain = np.random.default_rng(seed).normal(0, 3, (height, width, 1)).astype(np.float32)
    return np.asarray(np.clip(base + grain, 0, 255), np.uint8)


def strand_lines(picture: np.ndarray, arm_top: int, colour: tuple[int, int, int]) -> None:
    """The bail from the block's top to the split, then two arms up and out to `arm_top`."""
    cv2.line(picture, (150, 119), SPLIT, colour, 4)
    rise = BAIL_TOP - arm_top
    cv2.line(picture, SPLIT, (150 - rise, arm_top), colour, 3)
    cv2.line(picture, SPLIT, (150 + rise, arm_top), colour, 3)


def shop_photo(
    colour: tuple[int, int, int] = COPY, strand: tuple[int, int, int] = STRAND
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The shop's photo (BGR), its cut-out's soft mask (block, bail and the arms' short ends) and
    the product's body (the block, printed around `colour`)."""
    photo = np.full((PHOTO, PHOTO, 3), WHITE, np.uint8)
    rng = np.random.default_rng(7)
    blocks = rng.integers(0, 90, size=(21, 11, 3)).astype(np.int16)
    print_ = np.repeat(np.repeat(blocks, 6, axis=0), 6, axis=1)[:120, :60]
    red = np.asarray(colour, np.int16) + print_ - 45
    photo[BLOCK] = np.clip(red, 0, 255).astype(np.uint8)
    strand_lines(photo, 70, strand)
    soft = (np.abs(photo.astype(np.int16) - 255).max(axis=2) > 30).astype(np.uint8) * 255
    body = np.zeros((PHOTO, PHOTO), np.uint8)
    body[BLOCK] = 255
    return photo, soft, body


def drawn_source(colour: tuple[int, int, int] = COPY) -> tuple[np.ndarray, np.ndarray]:
    """The model's copy in photo coordinates: the same shape, flat `colour`, its strand running
    far up; and where the copy's block is."""
    source = np.zeros((PHOTO, PHOTO, 3), np.uint8)
    source[BLOCK] = colour
    strand_lines(source, -60, STRAND)
    block = np.zeros((PHOTO, PHOTO), np.uint8)
    block[BLOCK] = 255
    return source, block


def copy_matrix(at: tuple[float, float], turn: float, size: float) -> np.ndarray:
    """Photo pixels to scene pixels: turned `turn` degrees and resized about the block's centre,
    the centre landing at `at`."""
    matrix = cv2.getRotationMatrix2D(CENTRE, turn, size).astype(np.float32)
    matrix[:, 2] += floats(at) - floats(CENTRE)
    return matrix


def drawing(
    matrix: np.ndarray,
    height: int = 700,
    width: int = 600,
    beside: bool = False,
    colour: tuple[int, int, int] = COPY,
    ground: np.ndarray | None = None,
) -> np.ndarray:
    """The picture model's drawing: the grainy surface (or `ground`) with its copy at `matrix`;
    `beside` puts a blue square to the copy's left."""
    out = surface(height, width) if ground is None else ground.copy()
    source, _ = drawn_source(colour)
    drawn = np.zeros((PHOTO, PHOTO), np.uint8)
    drawn[np.any(source > 0, axis=2)] = 255
    where = cv2.warpAffine(drawn, matrix, (width, height), flags=cv2.INTER_NEAREST) > 0
    copy = cv2.warpAffine(source, matrix, (width, height), flags=cv2.INTER_NEAREST)
    out[where] = copy[where]
    if beside:
        left, top = blue_square(matrix)
        out[top : top + 30, left : left + 30] = BLUE
    return out


def blue_square(matrix: np.ndarray) -> tuple[int, int]:
    box = copy_box(matrix, 700, 600)
    return round(box.left * 600) - 55, round((box.top + box.bottom) / 2 * 700) - 15


def placed(matrix: np.ndarray, mask: np.ndarray, height: int, width: int) -> np.ndarray:
    return cv2.warpAffine(mask, matrix, (width, height), flags=cv2.INTER_NEAREST) > 0


def copy_box(matrix: np.ndarray, height: int, width: int) -> Box:
    _, block = drawn_source()
    ys, xs = np.nonzero(placed(matrix, block, height, width))
    return Box(
        left=xs.min() / width,
        top=ys.min() / height,
        right=(xs.max() + 1) / width,
        bottom=(ys.max() + 1) / height,
    )


@pytest.fixture(autouse=True)
def border_cut(cut_out: StandInCutOut) -> None:
    """The fake cut-out marks what differs from the colour of the picture's border."""

    def answer(picture: PIL.Image.Image) -> np.ndarray:
        pixels = np.asarray(picture.convert("RGB"), np.float32)
        border = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
        unlike = np.abs(pixels - np.median(border, axis=0)).max(axis=2) > 40
        return np.asarray(unlike, np.uint8) * 255

    cut_out.answer = answer


class Finder:
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.keys: list[str] = []

    def __call__(self, key: str) -> Box | None:
        self.keys.append(key)
        if isinstance(self.answer, Exception):
            raise self.answer
        found: Box | None = self.answer
        return found


def stood_in(
    scene: np.ndarray,
    locate: Any,
    *,
    measure_person: Any = None,
    mm: float | None = None,
    true_scale: float | None = None,
    by_person: bool = False,
    shop: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
) -> paste_over_copy.StandIn | str:
    photo, soft, body = shop or shop_photo()
    return paste_over_copy.paste_over_copy(
        photo_key="photo.png",
        photo=photo,
        soft=soft,
        body=body,
        scene=scene,
        drawing="drawing.png",
        why="no fit",
        locate=locate,
        measure_person=measure_person,
        mm=mm,
        true_scale=true_scale,
        by_person=by_person,
    )


def reddish(pixels: np.ndarray) -> np.ndarray:
    return np.asarray(np.linalg.norm(pixels.astype(np.float32) - floats(COPY), axis=-1) < 70)


# --- The stand-in paste at the seam ---


def test_a_turned_smaller_copy_is_covered_and_the_real_product_pasted_at_its_join() -> None:
    truth = copy_matrix((300, 380), 25, 0.7)
    scene = drawing(truth)

    made = stood_in(scene, Finder(copy_box(truth, *scene.shape[:2])))

    assert isinstance(made, paste_over_copy.StandIn)
    assert np.allclose(made.matrix[:, :2], truth[:, :2], atol=0.06)
    centre = made.matrix[:, :2] @ floats(CENTRE) + made.matrix[:, 2]
    assert np.allclose(centre, truth[:, :2] @ floats(CENTRE) + truth[:, 2], atol=5)
    assert made.loose.startswith(
        "the model's copy didn't line up with the photo, so it was covered and the real "
        "product pasted over it at the copy's own size (true size unknown); the copy was "
    )
    assert " and turned " in made.loose and made.loose.endswith(" degrees")
    assert made.true_size is False
    # The real block's print is pasted where the copy was.
    _, _, body = shop_photo()
    inside = (
        cv2.erode(placed(made.matrix, body, *scene.shape[:2]).astype(np.uint8), np.ones((9, 9))) > 0
    )
    assert made.picture[inside].std() > 15
    # The strand above the join is the drawing's own, pixel for pixel.
    join_y = int((truth[:, :2] @ floats(SPLIT) + truth[:, 2])[1])
    assert np.array_equal(made.picture[: join_y - 8], scene[: join_y - 8])


def test_a_copy_turned_only_6_degrees_is_not_turned() -> None:
    truth = copy_matrix((300, 380), 6, 0.7)
    scene = drawing(truth)

    made = stood_in(scene, Finder(copy_box(truth, *scene.shape[:2])))

    assert isinstance(made, paste_over_copy.StandIn)
    assert made.matrix[0, 1] == pytest.approx(0, abs=1e-6)
    assert made.matrix[1, 0] == pytest.approx(0, abs=1e-6)
    assert "turned" not in made.loose


def test_a_true_scale_by_the_frame_pastes_at_that_scale_and_covers_the_rest_of_the_copy() -> None:
    truth = copy_matrix((300, 380), 0, 0.7)
    scene = drawing(truth)

    made = stood_in(scene, Finder(copy_box(truth, *scene.shape[:2])), true_scale=0.45)

    assert isinstance(made, paste_over_copy.StandIn)
    assert scale_of(made.matrix) == pytest.approx(0.45)
    assert "at true size by the frame; the copy was 1.5" in made.loose
    assert made.true_size is True
    _, block = drawn_source()
    _, _, body = shop_photo()
    copy = placed(truth, block, *scene.shape[:2])
    real = cv2.dilate(placed(made.matrix, body, *scene.shape[:2]).astype(np.uint8), np.ones((7, 7)))
    beside = copy & (real == 0)
    assert beside.sum() > 1000
    assert not reddish(made.picture[beside]).any()


def test_a_measured_person_sets_the_true_size() -> None:
    truth = copy_matrix((300, 380), 0, 0.7)
    scene = drawing(truth)
    measured = body_measure.BodyScale(30.0, {"neck": 30.0}, "median", "the woman")
    asked: list[str] = []

    def measure(key: str) -> body_measure.BodyScale:
        asked.append(key)
        return measured

    made = stood_in(
        scene, Finder(copy_box(truth, *scene.shape[:2])), measure_person=measure, mm=20.0
    )

    assert asked == ["drawing.png"]
    assert isinstance(made, paste_over_copy.StandIn)
    ys, xs = np.nonzero(made.solid)
    longest = max(ys.max() - ys.min(), xs.max() - xs.min()) + 1
    assert scale_of(made.matrix) * longest == pytest.approx(60.0, rel=0.01)
    assert "at true size by the person in the picture;" in made.loose
    assert made.true_size is True


def test_a_true_scale_set_by_the_person_is_said_as_by_the_person() -> None:
    truth = copy_matrix((300, 380), 0, 0.7)
    scene = drawing(truth)

    made = stood_in(
        scene, Finder(copy_box(truth, *scene.shape[:2])), true_scale=0.4, by_person=True
    )

    assert isinstance(made, paste_over_copy.StandIn)
    assert "at true size by the person in the picture;" in made.loose
    assert made.true_size is True


def test_a_person_not_measured_falls_back_to_the_frame() -> None:
    truth = copy_matrix((300, 380), 0, 0.7)
    scene = drawing(truth)

    made = stood_in(
        scene,
        Finder(copy_box(truth, *scene.shape[:2])),
        measure_person=lambda key: "no person",
        mm=20.0,
        true_scale=0.5,
    )

    assert isinstance(made, paste_over_copy.StandIn)
    assert scale_of(made.matrix) == pytest.approx(0.5)
    assert "at true size by the frame;" in made.loose


@pytest.mark.parametrize(
    ("locate", "reason"),
    [
        (None, "no finder to box the model's copy"),
        (Finder(RuntimeError("down")), "the finder failed (RuntimeError)"),
        (Finder(None), "the finder didn't see the model's copy"),
    ],
)
def test_the_finder_failing_gives_its_sentence(locate: Any, reason: str) -> None:
    scene = drawing(copy_matrix((300, 380), 0, 0.7))

    assert stood_in(scene, locate) == reason


def test_a_box_with_no_copy_in_it_gives_its_sentence() -> None:
    scene = surface(700, 600)

    made = stood_in(scene, Finder(Box(left=0.4, top=0.4, right=0.5, bottom=0.5)))

    assert made == "no copy of the product was found inside the finder's box"


def test_a_piece_reaching_far_outside_the_box_is_not_the_copy() -> None:
    scene = surface(700, 600)
    scene[290:306, 50:550] = COPY

    made = stood_in(scene, Finder(Box(left=0.45, top=0.4, right=0.55, bottom=0.45)))

    assert made == (
        "the piece the cut-out found in the finder's box reaches far outside it, so it is not "
        "the copy alone"
    )


def test_a_second_object_beside_the_copy_is_untouched_and_not_copied_into_the_cover() -> None:
    truth = copy_matrix((300, 380), 0, 0.7)
    scene = drawing(truth, beside=True)
    left, top = blue_square(truth)

    made = stood_in(scene, Finder(copy_box(truth, *scene.shape[:2])))

    assert isinstance(made, paste_over_copy.StandIn)
    square = (slice(top, top + 30), slice(left, left + 30))
    assert np.array_equal(made.picture[square], scene[square])
    assert made.covered is not None
    covered = made.covered > 0
    blue = np.linalg.norm(made.picture.astype(np.float32) - floats(BLUE), axis=-1) < 80
    assert not (blue & covered).any()


def test_the_cover_map_is_whole_over_the_copy_and_zero_past_its_fade() -> None:
    truth = copy_matrix((300, 380), 0, 0.7)
    scene = drawing(truth)

    made = stood_in(scene, Finder(copy_box(truth, *scene.shape[:2])))

    assert isinstance(made, paste_over_copy.StandIn)
    assert made.covered is not None
    assert made.covered.dtype == np.float32
    assert made.covered.shape == scene.shape[:2]
    _, block = drawn_source()
    copy = placed(truth, block, *scene.shape[:2]).astype(np.uint8)
    assert (made.covered[copy > 0] == 1.0).all()
    source, _ = drawn_source()
    drawn = placed(truth, np.any(source > 0, axis=2).astype(np.uint8), *scene.shape[:2])
    far = cv2.dilate(drawn.astype(np.uint8), np.ones((41, 41), np.uint8)) == 0
    assert (made.covered[far] == 0).all()
    assert made.covered.min() >= 0 and made.covered.max() <= 1


def test_with_no_donor_surface_the_cover_is_the_same_on_two_runs() -> None:
    # The copy fills most of a small picture, so no stretch of surface beside it is free.
    truth = copy_matrix((80, 100), 0, 0.5)
    scene = drawing(truth, height=200, width=160)
    box = copy_box(truth, 200, 160)

    first = stood_in(scene, Finder(box), true_scale=0.3)
    second = stood_in(scene, Finder(box), true_scale=0.3)

    assert isinstance(first, paste_over_copy.StandIn)
    assert isinstance(second, paste_over_copy.StandIn)
    assert np.array_equal(first.picture, second.picture)


def test_the_drawn_strand_stays_on_top_of_the_product_at_the_join() -> None:
    truth = copy_matrix((350, 500), 0, 2.0)
    scene = drawing(truth, 900, 700)
    gold = (40, 180, 220)

    made = stood_in(scene, Finder(copy_box(truth, 900, 700)), shop=shop_photo(strand=gold))

    assert isinstance(made, paste_over_copy.StandIn)
    join = truth[:, :2] @ floats(SPLIT) + truth[:, 2]
    ys, xs = np.mgrid[:900, :700]
    # Just above the join, where the real product's top meets the strand's two arms (the walk
    # up the bail stops a few pixels above where the arms part).
    near = (np.hypot(xs - join[0], ys - (join[1] - 8)) < 6) & (ys <= join[1] - 8)
    strand = near & (np.abs(scene.astype(np.int16) - 40).max(axis=2) < 10)
    assert strand.sum() > 10
    assert np.array_equal(made.picture[strand], scene[strand])


def test_a_product_bigger_than_its_copy_takes_the_copys_light_not_the_surfaces() -> None:
    grey = (128, 128, 128)
    pink = np.full((700, 600, 3), (150, 110, 230), np.uint8)
    truth = copy_matrix((300, 380), 0, 0.5)
    scene = drawing(truth, colour=grey, ground=pink)
    shop = shop_photo(colour=grey)

    made = stood_in(scene, Finder(copy_box(truth, 700, 600)), true_scale=1.0, shop=shop)

    assert isinstance(made, paste_over_copy.StandIn)
    product = placed(made.matrix, shop[2], 700, 600).astype(np.uint8)
    inside = cv2.erode(product, np.ones((9, 9), np.uint8)) > 0
    red_over_blue = made.picture[inside][:, 2].astype(np.float32) - made.picture[inside][:, 0]
    assert abs(float(red_over_blue.mean())) < 10


def test_the_copys_shadow_beside_it_is_covered_too() -> None:
    truth = copy_matrix((300, 380), 0, 0.7)
    scene = drawing(truth)
    box = copy_box(truth, 700, 600)
    right, top, bottom = round(box.right * 600), round(box.top * 700), round(box.bottom * 700)
    middle = (top + bottom) // 2
    shade = (slice(middle, bottom), slice(right, right + 14))
    scene[shade] = (scene[shade].astype(np.int16) - 35).clip(0, 255).astype(np.uint8)

    made = stood_in(scene, Finder(box), true_scale=0.45)

    assert isinstance(made, paste_over_copy.StandIn)
    outer = (slice(middle, bottom), slice(right + 8, right + 14))
    around = (slice(middle, bottom), slice(right + 40, right + 60))
    assert abs(float(made.picture[outer].mean()) - float(scene[around].mean())) < 8


def test_a_copy_cut_by_the_frames_edge_is_still_pasted_over() -> None:
    truth = copy_matrix((15, 380), 0, 0.7)
    scene = drawing(truth)
    box = copy_box(truth, 700, 600)

    made = stood_in(scene, Finder(box.model_copy(update={"left": -0.03})))

    assert isinstance(made, paste_over_copy.StandIn)


# --- The product's own parts ---


def own(soft: np.ndarray, body: np.ndarray) -> paste_over_copy.Product:
    return paste_over_copy.own_parts(soft, body)


def block_with(lines: list[tuple[tuple[int, int], tuple[int, int]]]) -> tuple[Any, Any]:
    soft = np.zeros((200, 200), np.uint8)
    body = np.zeros((200, 200), np.uint8)
    body[100:160, 80:120] = 255
    soft[body > 0] = 255
    for start, end in lines:
        cv2.line(soft, start, end, 255, 2)
    return soft, body


def test_one_line_leading_out_joins_at_its_far_end() -> None:
    soft, body = block_with([((100, 99), (100, 40))])

    product = own(soft, body)

    assert product.join is not None
    assert product.join[1] == pytest.approx(40, abs=1)
    assert product.join[0] == pytest.approx(100, abs=1.5)
    assert product.solid[60, 100] == 255


def test_a_line_that_splits_after_10_px_joins_at_the_split() -> None:
    soft, body = block_with([((100, 99), (100, 89)), ((100, 89), (60, 40)), ((100, 89), (140, 40))])

    product = own(soft, body)

    assert product.join is not None
    assert 84 <= product.join[1] <= 90
    assert product.solid[60, 75] == 0


def test_no_line_has_no_join() -> None:
    soft, body = block_with([])

    product = own(soft, body)

    assert product.join is None
    assert product.centre == pytest.approx((99.5, 129.5))
    assert np.array_equal(product.solid, body)


# --- Through the core flow ---


def saved(pixels_bgr: np.ndarray) -> str:
    out = io.BytesIO()
    PIL.Image.fromarray(np.ascontiguousarray(pixels_bgr[:, :, ::-1])).save(out, format="PNG")
    return file_store.save("picture.png", out.getvalue())


def test_a_copy_that_never_lines_up_is_pasted_over_as_a_stand_in(
    monkeypatch: pytest.MonkeyPatch, cut_out: StandInCutOut
) -> None:
    cut_out.answer = None  # The shop photo is cut by its plain background.
    photo, _, _ = shop_photo()
    truth = copy_matrix((540, 900), 25, 2.0)
    scene = drawing(truth, FRAME_HEIGHT, FRAME_WIDTH)
    monkeypatch.setattr(new_place, "edit_picture", lambda **kwargs: saved(scene))
    relit: list[dict[str, Any]] = []

    def relight(**kwargs: Any) -> tuple[np.ndarray, str]:
        relit.append(kwargs)
        return kwargs["picture"], ""

    monkeypatch.setattr(paste_relight, "relit_or_plain", relight)
    finder = Finder(copy_box(truth, FRAME_HEIGHT, FRAME_WIDTH))

    def border(picture: PIL.Image.Image) -> np.ndarray:
        pixels = np.asarray(picture.convert("RGB"), np.float32)
        if pixels.shape[:2] == (PHOTO, PHOTO):
            return (np.abs(pixels - 255).max(axis=2) > 30).astype(np.uint8) * 255
        edge = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
        unlike = np.abs(pixels - np.median(edge, axis=0)).max(axis=2) > 40
        return np.asarray(unlike, np.uint8) * 255

    cut_out.answer = border

    made = new_place.make(None, saved(photo), "a neck", 0.3, 45, no_people=False, locate=finder)

    assert made.lined_up
    assert made.found.startswith(f"{new_place.STAND_IN}, after: ")
    assert made.loose.startswith("the model's copy didn't line up with the photo, so it was")
    (asked,) = relit
    assert asked["covered"] is not None and asked["covered"].max() == 1.0


def test_the_stand_in_notice_is_a_developer_failure_kind() -> None:
    kind = notices.NEW_PLACE_STAND_IN
    assert kind.name == "new_place_stand_in"
    assert kind.failure is True
