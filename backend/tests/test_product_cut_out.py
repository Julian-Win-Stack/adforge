"""The cut-out model that finds a product in a shop photo, and what code makes of its soft mask
(jobs.product_cut_out): the solid body to paste, the checks on a body, what is laid on the
canvas, and the photo's background taken out of thin laid parts.

The model never runs here but in tests marked `real_cut_out` (conftest's `cut_out` stand-in
marks what differs from a photo's plain background); the picture logic runs on small masks and
photos drawn by each test."""

import fcntl
import io
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np
import numpy.typing as npt
import PIL.Image
import PIL.ImageDraw
import pytest
from pytest_django import Settings

from adforge import file_store
from jobs import product_cut_out
from jobs.product_cut_out import Pixels
from tests.conftest import StandInCutOut

BEIGE = (236, 229, 206)
DARK = (40, 40, 60)


@pytest.fixture(autouse=True)
def _weights_where_the_image_puts_them(request: pytest.FixtureRequest, settings: Settings) -> None:
    """The names of kept masks below carry the weights file's name the backend image gives."""
    if request.node.get_closest_marker("real_cut_out") is None:
        settings.CUT_OUT_WEIGHTS = "/opt/models/birefnet-general-lite.onnx"


def _canvas(width: int, height: int) -> Pixels:
    return np.zeros((height, width), np.uint8)


def _disk(mask: Pixels, centre: tuple[int, int], radius: int) -> Pixels:
    cv2.circle(mask, centre, radius, 255, -1)
    return mask


def _box_of(mask: Pixels) -> tuple[int, int, int, int]:
    rows, columns = np.nonzero(mask)
    return int(columns.min()), int(rows.min()), int(columns.max()), int(rows.max())


def _photo(drawing: Pixels, colour: tuple[int, int, int] = DARK) -> str:
    """A shop photo: what `drawing` marks in `colour` on a plain beige background, stored."""
    picture = np.full((*drawing.shape, 3), BEIGE, np.uint8)
    picture[drawing > 0] = colour
    out = io.BytesIO()
    PIL.Image.fromarray(picture).save(out, format="PNG")
    return file_store.save("photo.png", out.getvalue())


# The solid body (`rigid`).


def test_a_long_thin_line_leading_out_of_the_product_is_not_its_body() -> None:
    soft = _disk(_canvas(400, 400), (200, 300), 40)
    soft[40:262, 199:202] = 255

    body = product_cut_out.rigid(soft)

    left, top, right, bottom = _box_of(body)
    assert (left, right) == (160, 240) and bottom == 340
    # The line's few pixels within the body's own rounded edge stay with it.
    assert 245 <= top <= 262


def test_parts_joined_by_a_short_link_are_all_body() -> None:
    soft = _disk(_canvas(300, 200), (80, 100), 40)
    _disk(soft, (210, 100), 40)
    soft[99:102, 115:176] = 255

    body = product_cut_out.rigid(soft)

    assert _box_of(body) == (40, 60, 250, 140)
    assert body[100, 145] == 255


def test_the_thick_bail_where_a_strand_meets_the_product_stays_with_it() -> None:
    soft = _disk(_canvas(300, 800), (150, 700), 40)
    # A bail 12 pixels wide above the product, and the chain, 3 wide, running up from it.
    soft[646:662, 144:156] = 255
    soft[40:646, 149:152] = 255

    body = product_cut_out.rigid(soft)

    _, top, _, bottom = _box_of(body)
    assert 640 <= top <= 650 and bottom == 740
    assert body[650, 150] == 255
    assert not body[600, 150]


def test_a_product_that_is_all_strand_is_kept_whole() -> None:
    soft = _canvas(300, 300)
    cv2.circle(soft, (150, 150), 100, 255, 3)

    body = product_cut_out.rigid(soft)

    assert (body > 0).sum() == (soft > 0).sum()


def test_specks_apart_from_the_product_are_not_its_body() -> None:
    soft = _disk(_canvas(300, 300), (100, 150), 40)
    _disk(soft, (250, 40), 6)

    body = product_cut_out.rigid(soft)

    assert _box_of(body) == (60, 110, 140, 190)


def test_a_mask_with_nothing_solid_has_no_body() -> None:
    soft = np.full((50, 50), 100, np.uint8)

    assert not product_cut_out.rigid(soft).any()


def test_in_a_boxed_cut_out_a_solid_piece_reaching_the_cut_is_chain() -> None:
    soft = _disk(_canvas(300, 300), (150, 180), 40)
    # Thick chain links reaching the top of the cut, joined to the product by a short link.
    soft[0:115, 135:165] = 255
    soft[115:142, 149:152] = 255
    edge = np.zeros_like(soft)
    edge[0:2, :] = 1

    assert _box_of(product_cut_out.rigid(soft))[1] == 0
    left, top, right, bottom = _box_of(product_cut_out.rigid(soft, edge))
    assert (left, right, bottom) == (110, 190, 220) and top >= 125


def test_in_a_boxed_cut_out_a_short_thin_part_reaching_the_cut_is_a_strand() -> None:
    soft = _disk(_canvas(200, 200), (100, 130), 50)
    soft[40:81, 99:102] = 255
    edge = np.zeros_like(soft)
    edge[40:42, :] = 1

    assert _box_of(product_cut_out.rigid(soft))[1] == 40
    assert _box_of(product_cut_out.rigid(soft, edge))[1] >= 66


# Checks on a body.


def test_a_body_near_the_photos_top_or_bottom_reaches_it() -> None:
    assert product_cut_out.reaches_top_or_bottom(_disk(_canvas(100, 100), (50, 41), 40))
    assert product_cut_out.reaches_top_or_bottom(_disk(_canvas(100, 100), (50, 58), 40))
    assert not product_cut_out.reaches_top_or_bottom(_disk(_canvas(100, 100), (50, 50), 40))
    assert not product_cut_out.reaches_top_or_bottom(_canvas(100, 100))


def test_a_thin_part_of_the_body_at_the_cut_is_a_strand_left_in_it() -> None:
    blank = _photo(_canvas(400, 400))
    product_cut_out.remember_box(blank, (0.375, 0.375, 0.625, 0.625))
    # The kept area runs from 135 to 265 each way.
    product = _disk(_canvas(400, 400), (200, 200), 40)
    with_strand = product.copy()
    with_strand[135:165, 199:202] = 255
    thick_at_cut = _disk(_canvas(400, 400), (200, 180), 46)

    assert product_cut_out.reaches_cut_edge(blank, with_strand)
    assert not product_cut_out.reaches_cut_edge(blank, product)
    assert not product_cut_out.reaches_cut_edge(blank, thick_at_cut)


def test_a_photo_without_a_remembered_box_has_no_cut_to_reach() -> None:
    body = _canvas(400, 400)
    body[0:200, 199:202] = 255
    body = _disk(body, (200, 200), 40)

    assert not product_cut_out.reaches_cut_edge(_photo(_canvas(400, 400)), body)


# Soft masks, made once per photo and kept.


def test_a_photos_soft_mask_is_made_once_and_kept(cut_out: StandInCutOut) -> None:
    photo = _photo(_disk(_canvas(200, 120), (100, 60), 30))

    first = product_cut_out.soft_mask(photo)
    second = product_cut_out.soft_mask(photo)

    assert cut_out.sizes == [(200, 120)]
    assert np.array_equal(first, second)
    assert first[60, 100] == 255 and first[5, 5] == 0
    assert file_store.exists(f"cut-outs/birefnet-general-lite-{_sha24(photo)}.png")


def test_a_mask_from_another_model_file_is_not_reused(
    cut_out: StandInCutOut, settings: Settings
) -> None:
    photo = _photo(_disk(_canvas(200, 120), (100, 60), 30))
    product_cut_out.soft_mask(photo)

    settings.CUT_OUT_WEIGHTS = "/opt/models/a-newer-model.onnx"
    product_cut_out.soft_mask(photo)

    assert len(cut_out.sizes) == 2


def test_the_same_photo_stored_twice_shares_its_soft_mask(cut_out: StandInCutOut) -> None:
    drawing = _disk(_canvas(200, 120), (100, 60), 30)

    product_cut_out.soft_mask(_photo(drawing))
    product_cut_out.soft_mask(_photo(drawing))

    assert len(cut_out.sizes) == 1


def test_a_turned_phone_photo_is_cut_upright(cut_out: StandInCutOut) -> None:
    picture = PIL.Image.new("RGB", (200, 100), BEIGE)
    picture.paste(DARK, (20, 20, 60, 80))
    exif = PIL.Image.Exif()
    exif[0x0112] = 6  # Turned: shown upright it is 100 wide and 200 tall.
    out = io.BytesIO()
    picture.save(out, format="JPEG", exif=exif.tobytes())

    mask = product_cut_out.soft_mask(file_store.save("turned.jpg", out.getvalue()))

    assert mask.shape == (200, 100)
    assert cut_out.sizes == [(100, 200)]


def test_a_worn_photo_is_cut_only_around_the_products_box(cut_out: StandInCutOut) -> None:
    drawing = _disk(_canvas(1000, 800), (500, 400), 40)
    drawing[0:300, 100:200] = 255  # Something else in the photo, far from the product.
    photo = _photo(drawing)
    box = (0.46, 0.45, 0.54, 0.55)

    soft = product_cut_out.soft_mask_in(photo, box)

    # The model ran on a square 1.25 times the box's longer side (80 x 1.25 = 100).
    assert cut_out.sizes == [(100, 100)]
    assert soft[400, 500] == 255
    assert not soft[100, 150]
    # Only the box grown by 15% of its size each way is kept: 448 to 552 across.
    assert not soft[:, :448].any() and not soft[:, 553:].any()
    assert file_store.exists(f"cut-outs/birefnet-general-lite-{_sha24(photo)}-460-450-540-550.png")


def test_a_worn_photos_cut_is_made_once_per_box(cut_out: StandInCutOut) -> None:
    photo = _photo(_disk(_canvas(1000, 800), (500, 400), 40))
    box = (0.46, 0.45, 0.54, 0.55)

    product_cut_out.soft_mask_in(photo, box)
    product_cut_out.soft_mask_in(photo, box)
    product_cut_out.soft_mask_in(photo, box, around=3.0, margin=1.0)

    assert cut_out.sizes == [(100, 100), (240, 240)]
    sha = _sha24(photo)
    assert file_store.exists(f"cut-outs/birefnet-general-lite-{sha}-460-450-540-550-a300-m100.png")


def test_the_cut_stays_inside_the_photo(cut_out: StandInCutOut) -> None:
    photo = _photo(_disk(_canvas(400, 300), (20, 20), 15))

    soft = product_cut_out.soft_mask_in(photo, (0.0, 0.0, 0.1, 0.1), around=10.0)

    # 10 times the box's 40 pixels is more than the photo's width and height: the whole photo.
    assert cut_out.sizes == [(400, 300)]
    assert soft[20, 20] == 255


def test_a_product_taller_than_the_photo_is_wide_is_cut_out_whole(
    cut_out: StandInCutOut,
) -> None:
    drawing = _canvas(300, 600)
    drawing[100:500, 60:240] = 255
    photo = _photo(drawing)

    soft = product_cut_out.soft_mask_in(photo, (0.2, 1 / 6, 0.8, 5 / 6))

    # 1.25 times its 400 pixels is wider than the photo: the cut keeps the photo's width and
    # the product's whole height, not a 300 px square that chops it.
    assert cut_out.sizes == [(300, 500)]
    assert soft[101, 150] == 255 and soft[498, 150] == 255


# The cut around a product's box.


def test_a_small_products_cut_is_a_square_three_times_its_longer_side() -> None:
    cut = product_cut_out.cut_around((1000, 800), (0.45, 0.45, 0.55, 0.55), 3.0)

    assert cut == (350, 250, 650, 550)


def test_a_cut_too_big_for_the_photo_is_clamped_per_side_and_keeps_the_product() -> None:
    # A board 1496 px tall in a photo 1124 px wide.
    tall = product_cut_out.cut_around((1124, 2000), (0.06, 271 / 2000, 0.94, 1767 / 2000), 3.0)
    # A product wider than the photo is tall.
    wide = product_cut_out.cut_around((2000, 1124), (271 / 2000, 0.06, 1767 / 2000, 0.94), 3.0)

    assert tall == (0, 0, 1124, 2000)
    assert wide == (0, 0, 2000, 1124)


def test_a_cut_clamped_on_one_side_stays_centred_on_the_other() -> None:
    cut = product_cut_out.cut_around((1000, 3000), (0.4, 0.45, 0.6, 0.55), 3.0)

    # 3 times the box's 300 px height is 900 px, both ways; the photo is 1000 px wide.
    assert cut == (50, 1050, 950, 1950)


# The remembered box and the body of a photo.


def test_a_photos_box_is_remembered_by_its_content() -> None:
    drawing = _disk(_canvas(200, 120), (100, 60), 30)
    photo = _photo(drawing)

    assert product_cut_out.saved_box(photo) is None
    product_cut_out.remember_box(photo, (0.1, 0.2, 0.3, 0.4))
    product_cut_out.remember_box(photo, (0.2, 0.3, 0.4, 0.5))

    assert product_cut_out.saved_box(photo) == (0.2, 0.3, 0.4, 0.5)
    assert product_cut_out.saved_box(_photo(drawing)) == (0.2, 0.3, 0.4, 0.5)


def test_the_body_of_a_plain_photo_comes_from_the_whole_photo(cut_out: StandInCutOut) -> None:
    drawing = _disk(_canvas(400, 400), (200, 300), 40)
    drawing[40:262, 199:202] = 255
    photo = _photo(drawing)

    soft, body = product_cut_out.body_of(photo)

    assert cut_out.sizes == [(400, 400)]
    assert soft[100, 200] == 255
    assert _box_of(body)[0::2] == (160, 240)


def test_the_body_of_a_worn_photo_comes_from_around_its_box(cut_out: StandInCutOut) -> None:
    drawing = _disk(_canvas(800, 800), (400, 420), 40)
    drawing[0:380, 399:402] = 255  # The chain, up to the photo's top.
    photo = _photo(drawing)
    box = (0.45, 0.475, 0.55, 0.575)

    given_soft, given_body = product_cut_out.body_of(photo, box)
    product_cut_out.remember_box(photo, box)
    _, remembered_body = product_cut_out.body_of(photo)

    assert not given_soft[:340].any()
    left, top, right, bottom = _box_of(given_body)
    assert (left, right, bottom) == (360, 440, 460) and 365 <= top <= 380
    assert np.array_equal(given_body, remembered_body)
    assert cut_out.sizes == [(100, 100)]


# What is laid on the canvas.


def test_a_compact_blob_apart_from_the_product_is_not_laid() -> None:
    body = _disk(_canvas(400, 300), (120, 150), 40)
    lay = np.asarray(cv2.GaussianBlur(_disk(body.copy(), (300, 150), 25), (0, 0), 2), np.uint8)

    laid = product_cut_out.product_only(lay, body)

    assert laid[150, 120] > 127
    assert not laid[:, 245:].any()
    assert np.array_equal(laid[:, :200], lay[:, :200])


def test_a_long_fine_chain_apart_from_the_product_is_laid() -> None:
    body = _disk(_canvas(400, 300), (120, 150), 40)
    lay = body.copy()
    lay[149:152, 170:390] = 255

    assert np.array_equal(product_cut_out.product_only(lay, body), lay)


def test_a_piece_touching_the_product_is_laid() -> None:
    body = _disk(_canvas(400, 300), (120, 150), 40)
    lay = _disk(body.copy(), (175, 150), 20)

    assert np.array_equal(product_cut_out.product_only(lay, body), lay)


def test_a_worn_photo_is_laid_with_its_chains_ends_and_without_skin(
    cut_out: StandInCutOut,
) -> None:
    drawing = _disk(_canvas(800, 800), (400, 420), 40)
    drawing[0:380, 399:402] = 255  # The chain.
    drawing[400:440, 440:700] = 255  # A finger touching the product, thicker than a chain.
    photo = _photo(drawing)
    product_cut_out.remember_box(photo, (0.45, 0.475, 0.55, 0.575))
    soft, body = product_cut_out.body_of(photo)

    lay = product_cut_out.laying_mask(photo, soft, body)

    # The wide cut reaches one body length past the box: the chain is laid up to there.
    rows = np.flatnonzero(lay[:, 400] > 127)
    assert rows.min() < 330 and rows.min() >= 290
    assert lay[350, 400] > 127 and lay[420, 400] > 127
    assert not (lay[:, 470:] > 127).any()


def test_a_plain_photo_is_laid_as_its_own_cut_out() -> None:
    photo = _photo(_canvas(400, 300))
    body = _disk(_canvas(400, 300), (120, 150), 40)
    soft = _disk(body.copy(), (300, 150), 25)

    lay = product_cut_out.laying_mask(photo, soft, body)

    assert np.array_equal(lay, product_cut_out.product_only(soft, body))
    assert not lay[:, 260:].any()


# The photo's background taken out of thin laid parts.


def test_a_thin_chain_over_skin_is_laid_in_its_own_colour() -> None:
    skin, silver = (215, 160, 135), (190, 192, 198)
    photo = np.full((200, 200, 3), skin, np.uint8)
    body = _disk(_canvas(200, 200), (100, 140), 30)
    photo[body > 0] = silver
    # A chain 3 wide whose pixels are half silver, half the skin behind it; its middle purer.
    photo[20:110, 99:102] = (np.asarray(skin) + np.asarray(silver)) // 2
    photo[20:110, 100] = (np.asarray(skin) * 0.2 + np.asarray(silver) * 0.8).astype(np.uint8)
    lay = body.copy()
    lay[20:110, 99:102] = 255

    out = product_cut_out.without_fringe(photo, lay, body)

    def lab(pixel: Pixels) -> npt.NDArray[np.int64]:
        return np.asarray(cv2.cvtColor(pixel.reshape(1, 1, 3), cv2.COLOR_RGB2LAB)[0, 0], np.int64)

    # Along the way from the skin's colour to the metal's, a thin chain is pushed past its own
    # half-skin pixels, as far as the metal or further.
    away = lab(np.asarray(silver, np.uint8))[1:] - lab(np.asarray(skin, np.uint8))[1:]
    before = int(np.dot(lab(photo[60, 99])[1:] - lab(np.asarray(skin, np.uint8))[1:], away))
    after = int(np.dot(lab(out[60, 99])[1:] - lab(np.asarray(skin, np.uint8))[1:], away))
    assert after >= np.dot(away, away) > before
    assert abs(lab(out[60, 99])[0] - lab(photo[60, 99])[0]) <= 2
    assert np.abs(_chroma(out[150:, :50]) - _chroma(photo[150:, :50])).max() <= 2


def test_the_products_outer_pixels_take_the_colour_inside_them() -> None:
    photo = np.full((200, 200, 3), (215, 160, 135), np.uint8)
    body = _disk(_canvas(200, 200), (100, 100), 40)
    photo[body > 0] = (60, 90, 200)
    ring = (body > 0) & (cv2.erode(body, np.ones((5, 5), np.uint8)) == 0)
    photo[ring] = (180, 120, 140)  # The background bled into its outer 2 pixels.

    out = product_cut_out.without_fringe(photo, body, body)

    chroma = _chroma(out)
    assert np.abs(chroma[100, 61] - chroma[100, 100]).max() <= 3
    assert np.abs(chroma[100, 100] - _chroma(photo)[100, 100]).max() <= 2


def test_a_photo_with_nothing_laid_past_its_body_keeps_its_colours_inside() -> None:
    photo = np.full((100, 100, 3), (60, 90, 200), np.uint8)
    body = _disk(_canvas(100, 100), (50, 50), 30)

    out = product_cut_out.without_fringe(photo, body, body)

    assert np.abs(_chroma(out) - _chroma(photo)).max() <= 2


# Masks kept in the file store.


def test_a_saved_mask_opens_as_it_was() -> None:
    mask = _disk(_canvas(60, 40), (30, 20), 10)

    key = product_cut_out.save_mask(mask, "masks/one.png")

    assert np.array_equal(product_cut_out.open_mask(key), mask)


# Running the model: one run at a time on the machine, its session made once.


def test_two_runs_started_at_once_never_overlap(cut_out: StandInCutOut) -> None:
    cut_out.hold_seconds = 0.2
    picture = PIL.Image.new("RGB", (40, 40), BEIGE)
    runs = [threading.Thread(target=product_cut_out.run, args=(picture,)) for _ in range(3)]

    for each in runs:
        each.start()
    for each in runs:
        each.join()

    held = sorted(cut_out.held)
    assert len(held) == 3
    assert all(end <= start for (_, end), (start, _) in zip(held, held[1:], strict=False))


def test_a_run_waits_while_another_process_holds_the_machines_lock(
    cut_out: StandInCutOut,
) -> None:
    picture = PIL.Image.new("RGB", (40, 40), BEIGE)
    # A lock taken through a file opened apart from the run's is what another process holds.
    with open(product_cut_out.LOCK_FILE, "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        running = threading.Thread(target=product_cut_out.run, args=(picture,))
        running.start()
        time.sleep(0.3)
        assert cut_out.held == []
        fcntl.flock(other, fcntl.LOCK_UN)
    running.join(timeout=5)

    assert len(cut_out.held) == 1


class _FakeOnnx:
    """Takes onnxruntime's place: records each session made and the options it was given."""

    def __init__(self) -> None:
        self.made: list[tuple[str, object, list[str]]] = []

    class SessionOptions:
        intra_op_num_threads = 0
        enable_cpu_mem_arena = True
        enable_mem_pattern = True

    def InferenceSession(  # noqa: N802 (onnxruntime's name)
        self, path: str, options: object, providers: list[str]
    ) -> object:
        self.made.append((path, options, providers))
        return object()


@pytest.fixture
def fake_onnx(monkeypatch: pytest.MonkeyPatch) -> Iterator[_FakeOnnx]:
    import sys

    fake = _FakeOnnx()
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    product_cut_out.session.cache_clear()
    yield fake
    product_cut_out.session.cache_clear()


def test_the_models_session_is_made_once_and_gives_memory_back(
    fake_onnx: _FakeOnnx, settings: Settings
) -> None:
    settings.CUT_OUT_WEIGHTS = "/opt/models/birefnet-general-lite.onnx"

    first = product_cut_out.session()
    second = product_cut_out.session()

    assert first is second
    [(path, options, providers)] = fake_onnx.made
    assert path == "/opt/models/birefnet-general-lite.onnx"
    assert providers == ["CPUExecutionProvider"]
    assert options.intra_op_num_threads == 2  # type: ignore[attr-defined]
    assert options.enable_cpu_mem_arena is False  # type: ignore[attr-defined]
    assert options.enable_mem_pattern is False  # type: ignore[attr-defined]


# The model's own run is replaced in every test; kept here before that, to run it on a session
# that gives back what the test chose.
_REAL_INFER = product_cut_out.infer


class _Input:
    name = "input_image"


class _FakeSession:
    """Takes the model's session's place: keeps what it was given, gives back `logits`."""

    def __init__(self, logits: npt.NDArray[np.float32]) -> None:
        self.logits = logits
        self.given: dict[str, npt.NDArray[np.float32]] = {}

    def get_inputs(self) -> list[_Input]:
        return [_Input()]

    def run(self, _: None, feed: dict[str, npt.NDArray[np.float32]]) -> list[object]:
        self.given = feed
        return [self.logits]


def test_the_model_reads_the_picture_normalised_and_its_answer_becomes_a_soft_mask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logits = np.full((1, 1, 1024, 1024), -6.0, np.float32)
    logits[..., 512:] = 6.0  # Sure the right half is the object.
    fake = _FakeSession(logits)
    monkeypatch.setattr(product_cut_out, "session", lambda: fake)
    picture = PIL.Image.new("RGB", (200, 100), (255, 128, 0))

    mask = _REAL_INFER(picture)

    [batch] = fake.given.values()
    assert list(fake.given) == ["input_image"]
    assert batch.shape == (1, 3, 1024, 1024) and batch.dtype == np.float32
    # Divided by its own largest value, then by ImageNet's mean and spread, channel first.
    expected = (np.asarray([1.0, 128 / 255, 0.0]) - (0.485, 0.456, 0.406)) / (0.229, 0.224, 0.225)
    assert np.allclose(batch[0, :, 500, 500], expected, atol=0.01)
    assert mask.shape == (100, 200) and mask.dtype == np.uint8
    assert mask[50, 10] == 0 and mask[50, 190] == 255


def test_a_remembered_box_that_cant_be_read_is_no_box() -> None:
    photo = _photo(_canvas(100, 100))
    product_cut_out.remember_box(photo, (0.1, 0.2, 0.3, 0.4))
    name = f"cut-outs/box-{_sha24(photo)}.json"
    file_store.delete(name)
    file_store.save(name, b"[0.1, 0.2")  # A save cut off.

    assert product_cut_out.saved_box(photo) is None


# The real model (only where its weights file is).


@pytest.mark.real_cut_out
def test_the_real_model_finds_the_products_solid_body(settings: Settings) -> None:
    if not Path(settings.CUT_OUT_WEIGHTS).is_file():
        pytest.skip("the cut-out model's weights file is not here")
    plain = PIL.Image.new("RGB", (400, 400), (245, 245, 245))
    draw = PIL.ImageDraw.Draw(plain)
    draw.ellipse((140, 200, 260, 320), fill=(180, 140, 60), outline=(120, 90, 30), width=4)
    with_chain = plain.copy()
    PIL.ImageDraw.Draw(with_chain).line((200, 20, 200, 200), fill=(150, 150, 150), width=3)

    boxes = []
    for picture in (plain, with_chain):
        out = io.BytesIO()
        picture.save(out, format="PNG")
        _, body = product_cut_out.body_of(file_store.save("real.png", out.getvalue()))
        boxes.append(_box_of(body))

    for left, _, right, bottom in boxes:
        assert abs(left - 140) <= 6 and abs(right - 260) <= 6 and abs(bottom - 320) <= 6
    assert abs(boxes[0][1] - 200) <= 6
    # The chain, 180 pixels long, is not body; only its few pixels at the body's edge stay.
    assert 180 <= boxes[1][1] <= 206


def _chroma(picture: Pixels) -> npt.NDArray[np.int64]:
    """Each pixel's colour without its brightness (Lab's a and b)."""
    return np.asarray(cv2.cvtColor(picture, cv2.COLOR_RGB2LAB)[..., 1:], np.int64)


def _sha24(key: str) -> str:
    import hashlib

    return hashlib.sha256(file_store.read(key)).hexdigest()[:24]


# Opening and growing a mask with a big round kernel, done by counting (`_opened`, `_grown_by`).


def _shapes(scale: float) -> Iterator[tuple[str, Pixels]]:
    """0/1 masks like shop photos give: the shapes `rigid` meets, `scale` times a 3000 px photo."""

    def at(value: float) -> int:
        return max(1, round(value * scale))

    def blank(height: float = 3000, width: float = 3000) -> Pixels:
        return np.zeros((at(height), at(width)), np.uint8)

    block = blank()
    block[at(750) : at(2250), at(900) : at(2100)] = 1
    yield "a block", block
    pendant = blank()
    cv2.circle(pendant, (at(1500), at(1900)), at(420), 1, -1)
    for top in (1100, 1900):
        cv2.line(pendant, (at(1500), at(1500)), (at(top), 0), 1, at(14))
    yield "a pendant on a chain to the photo's edge", pendant
    linked = blank()
    cv2.circle(linked, (at(900), at(1500)), at(380), 1, -1)
    cv2.circle(linked, (at(2100), at(1500)), at(340), 1, -1)
    cv2.line(linked, (at(1280), at(1500)), (at(1760), at(1500)), 1, at(9))
    yield "two parts joined by a thin link", linked
    cut_off = blank()
    cut_off[: at(2600), : at(1800)] = 1
    cv2.line(cut_off, (at(1800), at(1300)), (at(2999), at(1300)), 1, at(21))
    yield "a product cut off at two edges with a strap to a third", cut_off
    bail = blank(2000, 1400)
    cv2.ellipse(bail, (at(700), at(1200)), (at(330), at(520)), 20, 0, 360, 1, -1)
    cv2.line(bail, (at(700), at(700)), (at(300), at(40)), 1, at(11))
    cv2.circle(bail, (at(705), at(690)), at(46), 1, at(9))
    yield "a boxed cut-out with a bail", bail
    rng = np.random.default_rng(7)
    blobs = blank(1600, 1600)
    for _ in range(40):
        centre = tuple(at(int(v)) for v in rng.integers(100, 1500, 2))
        cv2.circle(blobs, centre, at(int(rng.integers(8, 160))), 1, -1)
    for _ in range(25):
        ends = [tuple(at(int(v)) for v in rng.integers(0, 1600, 2)) for _ in range(2)]
        cv2.line(blobs, ends[0], ends[1], 1, at(int(rng.integers(3, 15))))
    yield "random blobs and lines", blobs
    small = blank(4000, 3000)
    cv2.circle(small, (at(1500), at(2000)), at(300), 1, -1)
    cv2.line(small, (at(1500), at(1700)), (at(1500), at(200)), 1, at(10))
    yield "a small product in a tall photo", small
    yield "a mask filling the photo", np.ones((at(600), at(900)), np.uint8)
    yield "an empty mask", blank(600, 900)


@pytest.mark.parametrize("size", [15, 51, 75, 151])
def test_a_big_round_kernel_opens_and_grows_a_mask_exactly_as_opencv_does(size: int) -> None:
    disk = product_cut_out._disk(size)
    for name, mask in _shapes(0.15):
        want_open = cv2.morphologyEx(mask, cv2.MORPH_OPEN, disk)
        want_grown = cv2.dilate(mask, disk)
        got_open = product_cut_out._opened(mask, disk)
        got_grown = product_cut_out._grown_by(mask, disk)
        assert got_open.dtype == np.uint8 and got_grown.dtype == np.uint8, name
        assert np.array_equal(got_open, want_open), name
        assert np.array_equal(got_grown, want_grown), name


def test_the_kernel_a_5000_px_product_gives_still_counts_its_points_exactly() -> None:
    """The counts are whole numbers to well within the 0.5 the open and the grow cut at, for the
    biggest kernel a real photo gives: STRAND_SHARE of a product 5,000 px wide."""
    size = round(5000 * product_cut_out.STRAND_SHARE) | 1
    disk = product_cut_out._disk(size)
    rng = np.random.default_rng(3)
    mask = (rng.random((1600, 1600)) < 0.5).astype(np.uint8)
    mask[:800, :800] = 1
    counts = product_cut_out._points_on(mask, disk)
    assert np.abs(counts - np.round(counts)).max() < 0.01
    assert round(float(counts.max())) <= int(disk.sum())


def test_a_mask_opencv_must_open_itself_is_left_to_opencv() -> None:
    """A small kernel, or a mask that isn't 0 or 1, takes OpenCV's own call."""
    mask = np.zeros((60, 60), np.uint8)
    mask[10:50, 10:50] = 255
    for disk in (product_cut_out._disk(5), product_cut_out._disk(21)):
        assert np.array_equal(
            product_cut_out._opened(mask, disk), cv2.morphologyEx(mask, cv2.MORPH_OPEN, disk)
        )
        assert np.array_equal(product_cut_out._grown_by(mask, disk), cv2.dilate(mask, disk))
