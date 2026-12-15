"""A shop photo's separate things, each its own whole cut-out (spec #1688 part 3): which pieces
a shot pastes, the cut around them, their body, the cut-out's edge each piece borrows, the
worn photo's box carried over, and when today's cut-out is kept instead.

The pieces are made here from masks each test draws; the cut-out model is the test suite's
stand-in, answering with the mask a test gives (`cut_out.answer`)."""

import io
import itertools
from dataclasses import replace

import numpy as np
import PIL.Image
import pytest

from adforge import file_store
from agents.scene_agent import new_place_photo
from jobs import photo_pieces, product_cut_out
from jobs.photo_pieces import Piece

from .conftest import StandInCutOut

_seeds = itertools.count()


def test_the_photo_list_names_only_multiple_product_pieces() -> None:
    first = Piece(number=1, name="  jar   front  ", product=True, mask="mask.png", box=(0, 0, 1, 1))
    prop = replace(first, number=2, name="spoon", product=False)
    second = replace(first, number=3, name="jar\t back")
    assert photo_pieces.words([prop]) == ""
    assert photo_pieces.words([first, prop]) == ""
    assert photo_pieces.words([first, prop, second]) == "Pieces: a) jar front, b) jar back."


def noise(width: int, height: int) -> bytes:
    """A photo of its own (what is in it doesn't matter: masks are drawn), so no two share a
    content and nothing kept for one is found for another."""
    rng = np.random.default_rng(next(_seeds))
    out = io.BytesIO()
    PIL.Image.fromarray(rng.integers(0, 255, (height, width, 3), dtype=np.uint8)).save(
        out, format="PNG"
    )
    return out.getvalue()


def photo(width: int = 400, height: int = 400) -> str:
    return file_store.save("shop-photo.png", noise(width, height))


def mask_of(*boxes: tuple[int, int, int, int], width: int = 400, height: int = 400) -> np.ndarray:
    """0/255: the boxes (left, top, right, bottom in pixels) filled."""
    mask = np.zeros((height, width), np.uint8)
    for left, top, right, bottom in boxes:
        mask[top:bottom, left:right] = 255
    return mask


def piece(
    number: int,
    mask: np.ndarray,
    *,
    product: bool = True,
    name: str = "",
    covered_by: str = "",
) -> Piece:
    key = product_cut_out.save_mask(mask, f"photo-pieces/test-{number}.png")
    rows = np.flatnonzero(mask.any(axis=1))
    columns = np.flatnonzero(mask.any(axis=0))
    height, width = mask.shape
    return Piece(
        number=number,
        name=name or f"thing {number}",
        product=product,
        mask=key,
        box=(
            columns[0] / width,
            rows[0] / height,
            (columns[-1] + 1) / width,
            (rows[-1] + 1) / height,
        ),
        covered_by=covered_by,
    )


# --- which pieces a shot pastes ------------------------------------------------------------


def three(covered_by: str = "") -> list[Piece]:
    return [
        piece(1, mask_of((10, 10, 50, 50)), name="left jar", covered_by=covered_by),
        piece(2, mask_of((60, 10, 90, 50)), product=False, name="clove"),
        piece(3, mask_of((100, 10, 150, 50)), name="right jar"),
    ]


def test_with_no_name_every_product_piece_is_chosen_and_props_never_are() -> None:
    pieces = three()
    picked, unknown = photo_pieces.chosen(pieces, [])
    assert [(letter, p.name) for letter, p in picked] == [("a", "left jar"), ("b", "right jar")]
    assert unknown == []


@pytest.mark.parametrize("named", [["b"], ["B)"], [" b "], ["b)"]])
def test_a_named_letter_is_read_trimmed_lower_cased_and_without_its_bracket(
    named: list[str],
) -> None:
    picked, unknown = photo_pieces.chosen(three(), named)
    assert [(letter, p.name) for letter, p in picked] == [("b", "right jar")]
    assert unknown == []


def test_an_unknown_letter_pastes_every_product_piece_and_is_said() -> None:
    picked, unknown = photo_pieces.chosen(three(), ["z"])
    assert [letter for letter, _ in picked] == ["a", "b"]
    assert unknown == ["z"]


def test_a_photo_with_no_product_piece_has_nothing_to_choose() -> None:
    pieces = [piece(1, mask_of((10, 10, 50, 50)), product=False)]
    assert photo_pieces.chosen(pieces, ["a"]) == ([], ["a"])


def test_a_covered_piece_is_told_in_one_sentence_built_by_code() -> None:
    pieces = [
        piece(1, mask_of((10, 10, 50, 50)), name="carder", covered_by="A hand over its handle."),
        piece(2, mask_of((60, 10, 90, 50)), product=False, name="hand", covered_by="a sleeve"),
        piece(3, mask_of((100, 10, 150, 50)), name="board"),
    ]
    assert photo_pieces.covered(pieces) == (
        "Part of carder is hidden in the photo (a hand over its handle), so that part is "
        "missing from the paste: it looks whole only in a shot that covers the same spot "
        "again; elsewhere that part shows as missing."
    )


# --- the cut around the pieces ---------------------------------------------------------------


def test_the_cut_around_a_piece_near_the_corner_is_pushed_inside_the_photo() -> None:
    shop = photo()
    corner = piece(1, mask_of((0, 0, 40, 30)))

    key = photo_pieces.cut_around(shop, 2, [corner])

    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        assert opened.size == (64, 64)  # 1.6 times the box's longer side, 40
    assert photo_pieces.origin(key) == (0, 0)
    cut = product_cut_out.soft_mask(key)
    assert cut.shape == (64, 64)
    assert (cut[:30, :40] == 255).all() and not cut[30:, :].any() and not cut[:, 40:].any()


def test_the_cut_around_two_pieces_holds_both_and_nothing_else() -> None:
    shop = photo()
    left = piece(1, mask_of((100, 150, 150, 250)))
    right = piece(3, mask_of((250, 150, 300, 250)))
    prop = mask_of((180, 150, 220, 250))

    key = photo_pieces.cut_around(shop, 2, [left, right])

    x0, y0 = photo_pieces.origin(key) or (-1, -1)
    cut = product_cut_out.soft_mask(key)
    whole = np.zeros((400, 400), np.uint8)
    whole[y0 : y0 + cut.shape[0], x0 : x0 + cut.shape[1]] = cut
    assert (whole[150:250, 100:150] == 255).all() and (whole[150:250, 250:300] == 255).all()
    assert not (whole & prop).any()
    assert "pieces-1-3" in key


# --- the body of a pieces cut -------------------------------------------------------------


def pendant_on_a_chain() -> np.ndarray:
    """A solid pendant with a long thin chain leading out of its top."""
    mask = np.zeros((300, 300), np.uint8)
    mask[150:230, 110:190] = 255
    mask[20:150, 148:152] = 255
    return mask


def test_the_body_of_a_pieces_cut_leaves_a_thin_chain_out() -> None:
    key = file_store.save("cut.png", b"")
    product_cut_out.remember_pieces_mask(key, pendant_on_a_chain())

    soft, body = product_cut_out.body_of(key)

    assert (soft == pendant_on_a_chain()).all()
    assert body[190, 150] == 255
    assert not body[40:120, 148:152].any()


def test_the_body_of_two_jars_keeps_both() -> None:
    key = file_store.save("cut.png", b"")
    jars = mask_of((20, 50, 120, 250), (180, 50, 280, 250), width=300, height=300)
    product_cut_out.remember_pieces_mask(key, jars)

    _, body = product_cut_out.body_of(key)

    assert body[150, 70] == 255 and body[150, 230] == 255


# --- each piece takes today's cut-out's edge ------------------------------------------------


def edged(
    cut_out: StandInCutOut, today: np.ndarray, chosen: list[Piece], pieces: list[Piece]
) -> np.ndarray:
    shop = photo()
    cut_out.answer = lambda _: today
    made = new_place_photo._with_cut_out_edges(shop, shop, None, chosen, pieces)
    assert made is not None
    return made


def test_a_coarse_piece_over_a_fine_cut_out_takes_the_cut_outs_edge(
    cut_out: StandInCutOut,
) -> None:
    fine = mask_of((100, 100, 300, 300))
    coarse = piece(1, mask_of((97, 97, 303, 303)))

    made = edged(cut_out, fine, [coarse], [coarse])

    assert (made == fine).all()


def test_a_hole_the_cut_out_leaves_inside_a_piece_it_covers_is_filled(
    cut_out: StandInCutOut,
) -> None:
    board = piece(1, mask_of((100, 100, 300, 300)))
    with_a_band = mask_of((100, 100, 300, 300))
    with_a_band[195:205, 100:300] = 0  # a strip of the core: still 0.8 or more covered

    made = edged(cut_out, with_a_band, [board], [board])

    assert (made[195:205, 120:280] == 255).all()


def test_a_thin_piece_whose_middle_is_empty_gains_nothing(cut_out: StandInCutOut) -> None:
    # A cross's thin arm: 4 px wide, no core at this photo's reach (3 px).
    fine = mask_of((198, 100, 202, 300))
    coarse = piece(1, mask_of((198, 100, 203, 300)))

    made = edged(cut_out, fine, [coarse], [coarse])

    assert (made == fine).all()


def test_a_piece_the_cut_out_misses_keeps_its_own_mask(cut_out: StandInCutOut) -> None:
    # Today's cut-out took the resin half of the board only.
    board = piece(1, mask_of((100, 100, 300, 300)))
    half = mask_of((100, 100, 300, 160))

    made = edged(cut_out, half, [board], [board])

    assert (made == mask_of((100, 100, 300, 300))).all()


def test_a_prop_touching_a_piece_is_cleared(cut_out: StandInCutOut) -> None:
    jar = piece(1, mask_of((100, 100, 200, 300)))
    clove = piece(2, mask_of((200, 250, 240, 300)), product=False)
    lump = mask_of((100, 100, 200, 300), (200, 250, 240, 300))

    made = edged(cut_out, lump, [jar], [jar, clove])

    assert (made[100:300, 100:200] == 255).all()
    assert not made[250:300, 200:240].any()


def test_a_product_piece_not_named_is_cleared(cut_out: StandInCutOut) -> None:
    left = piece(1, mask_of((50, 100, 150, 300)))
    right = piece(2, mask_of((155, 100, 255, 300)))
    both = mask_of((50, 100, 255, 300))

    made = edged(cut_out, both, [left], [left, right])

    assert (made[100:300, 50:150] == 255).all()
    assert not made[100:300, 155:255].any()


# --- the worn or held photo's box ---------------------------------------------------------


def finder_cut(shop: str, at: tuple[int, int], size: int, box: product_cut_out.Box) -> str:
    """A finder's cut of the photo (`size` px square at `at`), its main-part box remembered."""
    key = file_store.save("in-scene/photo-2.png", noise(size, size))
    photo_pieces.remember_origin(key, *at)
    product_cut_out.remember_box(key, box)
    return key


def test_a_worn_photos_box_is_carried_when_it_holds_the_one_chosen_piece() -> None:
    shop = photo()
    pendant = np.zeros((400, 400), np.uint8)
    pendant[200:260, 170:230] = 255
    pendant[60:200, 198:202] = 255  # the chain, leading up out of the box
    one = piece(1, pendant)
    # The finder's box round the pendant in a cut at (100, 100), 200 px square.
    today = finder_cut(shop, (100, 100), 200, (0.35, 0.5, 0.65, 0.8))
    cut = photo_pieces.cut_around(shop, 2, [one], pendant)

    new_place_photo._carry_box(shop, today, (100, 100), cut, [one])

    assert product_cut_out.saved_box(cut) is not None
    _, body = product_cut_out.body_of(cut)
    x0, y0 = photo_pieces.origin(cut) or (0, 0)
    assert body[230 - y0, 200 - x0] == 255
    assert not body[80 - y0 : 150 - y0, 198 - x0 : 202 - x0].any()


def test_a_held_photos_box_round_one_of_two_chosen_pieces_is_not_carried() -> None:
    shop = photo()
    left = piece(1, mask_of((60, 150, 160, 250)))
    right = piece(2, mask_of((240, 150, 340, 250)))
    joint = mask_of((60, 150, 160, 250), (240, 150, 340, 250))
    today = finder_cut(shop, (0, 0), 400, (0.15, 0.375, 0.4, 0.625))
    cut = photo_pieces.cut_around(shop, 2, [left, right], joint)

    new_place_photo._carry_box(shop, today, (0, 0), cut, [left, right])

    assert product_cut_out.saved_box(cut) is None
    _, body = product_cut_out.body_of(cut)
    x0, y0 = photo_pieces.origin(cut) or (0, 0)
    assert body[200 - y0, 110 - x0] == 255 and body[200 - y0, 290 - x0] == 255


def test_a_sharpened_photo_keeps_its_selected_mask_and_box() -> None:
    original = photo(100, 80)
    sharpened = photo(200, 160)
    box = (0.2, 0.125, 0.8, 0.875)
    product_cut_out.remember_box(original, box)
    product_cut_out.remember_pieces_mask(original, mask_of((20, 10, 80, 70), width=100, height=80))

    new_place_photo._keep_sharpened_cut(original, sharpened)

    assert product_cut_out.saved_box(sharpened) == box
    kept = product_cut_out.pieces_mask(sharpened)
    assert kept is not None and kept.shape == (160, 200)
    assert (kept[24:136, 44:156] == 255).all()
    assert not kept[:, :38].any()
    assert not kept[:, 162:].any()


# --- least change: today's cut-out kept when it agrees ------------------------------------


def pieces_cut(shop: str, mask: np.ndarray) -> str:
    return photo_pieces.cut_around(shop, 2, [piece(1, mask)], mask)


def test_bodies_sharing_most_of_their_area_agree(cut_out: StandInCutOut) -> None:
    shop = photo()
    cut_out.answer = lambda _: mask_of((100, 100, 300, 300))
    # Shared 0.95 of the joined area: 200x200 against 200x190.
    cut = pieces_cut(shop, mask_of((100, 100, 300, 290)))
    assert new_place_photo._agrees(shop, None, cut)


def test_bodies_sharing_too_little_disagree(cut_out: StandInCutOut) -> None:
    shop = photo()
    cut_out.answer = lambda _: mask_of((100, 100, 300, 300))
    cut = pieces_cut(shop, mask_of((100, 100, 300, 260)))  # 0.8
    assert not new_place_photo._agrees(shop, None, cut)


def test_a_hand_inside_todays_body_counts_even_when_the_bodies_agree(
    cut_out: StandInCutOut,
) -> None:
    shop = photo()
    cut_out.answer = lambda _: mask_of((100, 100, 300, 300))
    cut = pieces_cut(shop, mask_of((100, 100, 300, 290)))
    hand = piece(2, mask_of((100, 290, 140, 300)), product=False)  # 1% of today's body

    assert new_place_photo._agrees(shop, None, cut)
    assert new_place_photo._others_inside(shop, None, [hand])


def test_a_comparison_that_fails_lets_the_pieces_win(
    cut_out: StandInCutOut, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = photo()
    cut_out.answer = lambda _: mask_of((100, 100, 300, 300))
    cut = pieces_cut(shop, mask_of((100, 100, 300, 300)))
    hand = piece(2, mask_of((0, 0, 10, 10)), product=False)

    def broken(key: str, box: object = None) -> object:
        raise OSError("the mask can't be read")

    monkeypatch.setattr(product_cut_out, "body_of", broken)

    assert not new_place_photo._agrees(shop, None, cut)
    assert new_place_photo._others_inside(shop, None, [hand])


# --- the paid calls and the notice (part 13) ----------------------------------------------


def test_the_splits_paid_calls_are_in_the_catalog_with_a_price_and_an_answer_time() -> None:
    from gateway import catalog
    from jobs import notices

    assert catalog.MODEL_FOR_PURPOSE["split_photo_into_things"] == "gpt-6.2-sol"
    assert catalog.MODEL_FOR_PURPOSE["cut_thing_from_photo"] == "fal-ai/sam-3/image"
    assert catalog.see_cost_usd("fal-ai/sam-3/image") > 0
    assert catalog.SLOW_ANSWER_SECONDS["cut_thing_from_photo"] == 300
    kind = notices.PHOTO_SPLIT_FAILED
    assert (kind.name, kind.for_owner, kind.failure) == ("photo_split_failed", False, True)


def test_nothing_outside_the_gateway_posts_to_fal() -> None:
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1]
    outside = [
        path
        for path in backend.rglob("*.py")
        if not {".venv", "gateway", "tests"} & set(path.relative_to(backend).parts)
        and path != backend / "adforge" / "settings.py"
    ]
    assert outside
    for path in outside:
        text = path.read_text()
        assert "FAL_BASE_URL" not in text and "fal.run" not in text, path
