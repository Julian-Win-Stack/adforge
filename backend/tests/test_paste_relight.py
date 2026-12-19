"""Seam C (spec #1640 part 6): the real product, pasted into a drawn picture, relit once by a
picture model to the picture's light. Code takes back only the product and a margin round it,
and keeps the relight only when the outline, scene colour drift and tint tests pass. The
picture model is faked at the gateway: a test's drawing gets the crop sent and gives back the
answer."""

import io
from collections.abc import Callable, Sequence
from decimal import Decimal

import cv2
import numpy as np
import PIL.Image
import pytest
from pytest_django import Settings

from adforge.retry import OutsideServiceDown
from agents.pause import StoppedByPause
from chat.models import Session
from gateway.fake import FakeModel
from gateway.gateway import checked_before_paid_work
from gateway.models import ModelCall
from gateway.types import RefusedForMoney
from jobs import paste_relight
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job

from .conftest import ScriptedProducer, recorded, shop_owner, signed_in_client
from .test_use_shop_photo_new_place import PLACE as PLACE_AND_LIGHT
from .test_use_shop_photo_new_place import made, plain_photo, plain_photo_in_chat

PURPOSE = paste_relight.PURPOSE
# The product: a silver plate with a dark engraved bar, laid 240 x 180 px in the frame.
PHOTO = 400
PRODUCT_W, PRODUCT_H = 240, 180
PLACE = (420, 860)
SILVER = (185, 185, 190)
# The drawn scene round it: a warm, slightly grainy skin tone (BGR, as the paste flow keeps
# pictures).
SKIN = (120, 150, 200)
NOT_RELIT = "the pasted product was not relit (the plain paste was kept): "


def solid_photo() -> np.ndarray:
    """The product's solid body in its photo (0 or 255), with a hole to give it an inner
    outline."""
    solid = np.zeros((PHOTO, PHOTO), np.uint8)
    left, top = (PHOTO - PRODUCT_W) // 2, (PHOTO - PRODUCT_H) // 2
    solid[top : top + PRODUCT_H, left : left + PRODUCT_W] = 255
    solid[top + 70 : top + 110, left + 100 : left + 140] = 0
    return solid


def laying() -> np.ndarray:
    """The matrix that lays the photo's product at PLACE in the frame."""
    left, top = (PHOTO - PRODUCT_W) // 2, (PHOTO - PRODUCT_H) // 2
    return np.asarray([[1, 0, PLACE[0] - left], [0, 1, PLACE[1] - top]], np.float32)


def laid_mask(matrix: np.ndarray | None = None) -> np.ndarray:
    laid = cv2.warpAffine(
        solid_photo(), matrix if matrix is not None else laying(), (FRAME_WIDTH, FRAME_HEIGHT)
    )
    return np.where(laid > 127, 255, 0).astype(np.uint8)


def pasted_picture() -> np.ndarray:
    """A drawn scene with the plain paste of the product in it: silver with a dark bar."""
    rng = np.random.default_rng(3)
    scene = np.empty((FRAME_HEIGHT, FRAME_WIDTH, 3), np.uint8)
    scene[:] = SKIN
    scene = np.clip(scene + rng.integers(-3, 4, scene.shape), 0, 255).astype(np.uint8)
    mask = laid_mask() > 0
    product = np.empty_like(scene)
    product[:] = SILVER
    x, y = PLACE
    product[y + 20 : y + 40, x + 30 : x + 210] = (60, 60, 60)
    scene[mask] = product[mask]
    return scene


def decoded(content: bytes) -> np.ndarray:
    with PIL.Image.open(io.BytesIO(content)) as opened:
        return np.ascontiguousarray(np.asarray(opened.convert("RGB"))[:, :, ::-1])


def encoded(pixels: np.ndarray) -> bytes:
    out = io.BytesIO()
    PIL.Image.fromarray(np.ascontiguousarray(pixels[:, :, ::-1])).save(out, format="PNG")
    return out.getvalue()


def product_in_sent(
    matrix: np.ndarray | None = None, covered: np.ndarray | None = None
) -> np.ndarray:
    """Where the product is in the crop sent (True on the product)."""
    x0, y0, x1, y1 = paste_relight.crop_for(laid_mask(matrix), covered)
    crop = laid_mask(matrix)[y0:y1, x0:x1]
    return cv2.resize(crop, paste_relight.SENT_SIZE, interpolation=cv2.INTER_NEAREST) > 127


Answer = Callable[[np.ndarray, np.ndarray], np.ndarray]


def answering(fake: FakeModel, answer: Answer, covered: np.ndarray | None = None) -> None:
    """The relight model answers with `answer(sent crop, product in it)`."""

    def draw(pictures: Sequence[bytes]) -> bytes:
        (sent,) = pictures
        return encoded(answer(decoded(sent), product_in_sent(covered=covered)))

    fake.draws(PURPOSE, draw)


def darker_and_warmer(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
    out = sent.astype(np.int16)
    out[product] = out[product] * 0.85 + np.array([0, 4, 10])
    return np.clip(out, 0, 255).astype(np.uint8)


def moving(covered: np.ndarray | None = None) -> Answer:
    """The product redrawn 8 frame pixels to the right."""

    def answer(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
        x0, _, x1, _ = paste_relight.crop_for(laid_mask(), covered)
        shift = round(8 * paste_relight.SENT_SIZE[0] / (x1 - x0))
        out = sent.copy()
        moved = np.roll(product, shift, axis=1)
        out[product] = SKIN
        out[moved] = np.roll(sent, shift, axis=1)[moved]
        return out

    return answer


def tinted(share: float) -> Answer:
    """The whole product tinted rose, `share` of the way to a strong rose."""

    def answer(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
        out = sent.astype(np.float32)
        rose = np.array([175, 140, 255], np.float32)
        out[product] = out[product] * (1 - share) + rose * share
        return np.clip(out, 0, 255).astype(np.uint8)

    return answer


def skin_brightened(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
    """The product kept, the skin round it lit up warm (a glow)."""
    near = cv2.dilate(product.astype(np.uint8), np.ones((81, 81), np.uint8)) > 0
    out = sent.astype(np.int16)
    out[near & ~product] += 45
    return np.clip(out, 0, 255).astype(np.uint8)


def sunset(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
    """The relight changes the scene to orange and leaves the dark product alone."""
    out = sent.astype(np.int16)
    out[~product] += (-60, -13, 42)
    return np.clip(out, 0, 255).astype(np.uint8)


def relit(
    picture: np.ndarray,
    *,
    job: Job | None = None,
    covered: np.ndarray | None = None,
    matrix: np.ndarray | None = None,
) -> tuple[np.ndarray, str]:
    return paste_relight.relit_or_plain(
        job=job,
        picture=picture,
        solid=solid_photo(),
        matrix=matrix if matrix is not None else laying(),
        what="starting picture",
        covered=covered,
    )


def margin() -> int:
    ys, xs = np.nonzero(laid_mask())
    longest = max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1
    return max(paste_relight.LEAST_MARGIN, round(paste_relight.MARGIN_SHARE * longest))


def farther_than(pixels: int) -> np.ndarray:
    """Every frame pixel farther than `pixels` from the product."""
    near = cv2.dilate(laid_mask(), np.ones((2 * pixels + 1,) * 2, np.uint8))
    return np.asarray(near == 0)


@pytest.fixture
def relighting(fake_model: FakeModel, db: None, settings: Settings) -> FakeModel:
    settings.FAL_KEY = "fal-test-key"
    return fake_model


@pytest.fixture
def job(db: None) -> Job:
    return Job.start(Session.objects.create(owner=shop_owner()))


def said(job: Job, kind: str) -> list[str]:
    assert job.session is not None
    return [text for _, text in recorded(signed_in_client(), str(job.session.pk), kind=kind)]


# The call (6.2)


def test_a_relight_that_only_darkens_and_warms_the_product_is_kept(
    relighting: FakeModel, job: Job
) -> None:
    answering(relighting, darker_and_warmer)
    picture = pasted_picture()

    out, words = relit(picture, job=job)

    assert words == paste_relight.RELIT
    inside = laid_mask() > 0
    assert out[inside].mean() < picture[inside].mean() - 10
    # Only the product and its margin come from the answer: the rest is the picture's own.
    outside = farther_than(3 * margin() + 2)
    assert np.array_equal(out[outside], picture[outside])
    (notice,) = said(job, "new_place_relit")
    assert notice.startswith("starting picture: the pasted product was relit ($0.15): ")
    assert "scene colour drift 0.0 (most 25)" in notice
    assert "1 relight call(s); sent crop and answers: " in notice
    assert paste_relight.RELIT == (
        "code relit the pasted product to this picture's light with a picture model, and laid "
        "the photo's outline back on it to check that its shape, size and place did not move; "
        "colours of the scene seen in its shiny surface are reflections, natural, not a colour "
        "fault"
    )


def test_one_recorded_paid_call_on_its_own_purpose_with_the_request_word_for_word(
    relighting: FakeModel, job: Job
) -> None:
    answering(relighting, darker_and_warmer)
    job.product.product_look = "A round silver pendant,  engraved   with a wave."
    job.product.save(update_fields=["product_look"])

    relit(pasted_picture(), job=job)

    (call,) = ModelCall.objects.filter(purpose=PURPOSE)
    assert call.model == "fal-ai/nano-banana-pro/edit"
    assert call.cost_usd == Decimal("0.15")
    assert call.job == job
    (prompt, pictures) = relighting.relights_sent[0]
    assert prompt == (
        "This photo shows the shop's product (A round silver pendant, engraved with a wave). "
        "The product was photographed in a studio and pasted into this photo, so its light does "
        "not match the scene and it looks pasted on. Relight ONLY the product so it truly "
        "belongs in this photo: the same light as falls on everything around it, and a natural "
        "soft contact shadow where it rests or touches. Do NOT change the product's shape, "
        "outline, size, position, angle or design. Do not change anything else in the photo."
    )
    with PIL.Image.open(io.BytesIO(pictures)) as sent:
        assert (sent.size, sent.format) == ((1024, 1536), "PNG")


def test_with_no_look_line_the_request_names_the_shops_product() -> None:
    assert paste_relight.prompt_for("").startswith(
        "This photo shows the shop's product. The product was photographed"
    )


def test_the_crop_is_never_under_640_by_960_for_a_small_product() -> None:
    solid = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.uint8)
    solid[1000:1040, 500:530] = 255

    x0, y0, x1, y1 = paste_relight.crop_for(solid, None)

    assert (x1 - x0, y1 - y0) == (640, 960)
    assert x0 <= 500 and x1 >= 530 and y0 <= 1000 and y1 >= 1040


def test_the_crop_is_four_product_heights_tall_upright_two_by_three_and_inside_the_frame() -> None:
    solid = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.uint8)
    solid[1600:1900, 900:1000] = 255

    x0, y0, x1, y1 = paste_relight.crop_for(solid, None)

    assert (x1 - x0, y1 - y0) == (800, 1200)
    assert 0 <= x0 and x1 <= FRAME_WIDTH and 0 <= y0 and y1 <= FRAME_HEIGHT


def test_the_crop_grows_to_hold_a_cover_map() -> None:
    solid = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.uint8)
    solid[1000:1040, 500:530] = 255
    covered = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.float32)
    covered[200:300, 100:200] = 1.0

    x0, y0, x1, y1 = paste_relight.crop_for(solid, covered)

    assert x0 <= 100 and y0 <= 200 and x1 >= 530 and y1 >= 1040
    assert (x1 - x0) * 3 == pytest.approx((y1 - y0) * 2, abs=3)


def test_with_the_switch_off_there_is_no_call_and_nothing_said(
    relighting: FakeModel, settings: Settings
) -> None:
    settings.RELIGHT = False
    picture = pasted_picture()

    out, words = relit(picture)

    assert out is picture and words == ""
    assert relighting.relights_sent == []


def test_with_no_key_there_is_no_call_and_nothing_said(
    fake_model: FakeModel, settings: Settings
) -> None:
    settings.FAL_KEY = ""
    picture = pasted_picture()

    out, words = relit(picture)

    assert out is picture and words == ""
    assert fake_model.relights_sent == []


# Taking the answer back (6.3)


def test_no_brightening_outside_the_product(relighting: FakeModel) -> None:
    answering(relighting, skin_brightened)
    picture = pasted_picture()

    out, words = relit(picture)

    assert words == paste_relight.RELIT
    beside = farther_than(7)
    assert (out[beside] <= picture[beside]).all()


# The outline, scene colour drift and tint tests


def test_a_sunset_answer_does_not_turn_the_dark_product_blue(
    relighting: FakeModel, job: Job
) -> None:
    product = laid_mask() > 0
    picture = np.empty((FRAME_HEIGHT, FRAME_WIDTH, 3), np.uint8)
    picture[~product] = (235, 221, 206)
    picture[product] = (34, 35, 38)
    answering(relighting, sunset)

    out, words = relit(picture, job=job)

    assert np.array_equal(out, picture), (
        f"Product median BGR changed from {np.median(picture[product], axis=0)} "
        f"to {np.median(out[product], axis=0)}"
    )
    assert words.startswith(NOT_RELIT + "refused by the drift test: ")
    (notice,) = said(job, "new_place_relight_dropped")
    assert "scene colour drift 74.4 (most 25)" in notice


@pytest.mark.parametrize(("drift", "kept"), [(24, True), (25, True), (26, False)])
def test_take_back_matches_the_scene_up_to_25_levels_of_drift(drift: int, kept: bool) -> None:
    picture, mask = pasted_picture(), laid_mask()
    bare = mask == 0
    rng = np.random.default_rng(2)
    picture[bare] = SKIN + rng.integers(-3, 4, (int(bare.sum()), 3))
    x0, y0, x1, y1 = box = paste_relight.crop_for(mask, None)
    answer = picture[y0:y1, x0:x1].copy()
    answer[..., 0] += drift

    result = paste_relight.take_back(picture, mask, box, answer)

    assert result.drift == pytest.approx(drift)
    assert result.kept == kept
    if kept:
        assert np.median(result.pixels[mask > 0], axis=0) == pytest.approx(SILVER, abs=2)


def test_take_back_has_zero_drift_when_there_is_no_ring() -> None:
    picture = np.full((48, 32, 3), 120, np.uint8)
    picture[:, 16:] = 180
    mask = np.full(picture.shape[:2], 255, np.uint8)
    answer = picture.copy()
    answer[..., 0] += 35

    result = paste_relight.take_back(picture, mask, (0, 0, 32, 48), answer)

    assert result.drift == 0


@pytest.mark.parametrize(("other_failure", "reason"), [("outline", "outline"), ("tint", "drift")])
def test_a_relight_refused_by_two_tests_tells_the_first_reason(
    relighting: FakeModel, other_failure: str, reason: str
) -> None:
    change = moving() if other_failure == "outline" else tinted(1.0)

    def shifted_answer(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
        out = change(sent, product)
        out[..., 0] += 36
        return out

    answering(relighting, shifted_answer)
    picture = pasted_picture()

    out, words = relit(picture)

    assert np.array_equal(out, picture)
    assert words.startswith(NOT_RELIT + f"refused by the {reason} test: ")
    assert "scene colour drift 36.0 (most 25)" in words
    if other_failure == "tint":
        moved = words.split("highlight colour moved ", 1)[1].split()[0]
        assert float(moved) > paste_relight.TINT_MOST


def test_an_answer_that_moves_the_product_8_px_is_refused_and_the_plain_paste_kept(
    relighting: FakeModel, job: Job
) -> None:
    answering(relighting, moving())
    picture = pasted_picture()

    out, words = relit(picture, job=job)

    assert np.array_equal(out, picture)
    assert words.startswith(NOT_RELIT + "refused by the outline test: outline best fit at ")
    (notice,) = said(job, "new_place_relight_dropped")
    assert notice.startswith(
        "starting picture: the pasted product was not relit, the plain paste was kept: "
        "refused by the outline test: "
    )
    assert notice.endswith(".")


def test_a_slight_rose_tint_is_softened_until_it_passes(relighting: FakeModel) -> None:
    answering(relighting, tinted(0.25))
    picture = pasted_picture()

    out, words = relit(picture)

    assert words == paste_relight.RELIT
    assert paste_relight.tint(picture, out, laid_mask()) <= paste_relight.TINT_MOST
    assert paste_relight.tint(picture, out, laid_mask()) > 0.5


def test_a_rose_tint_over_the_limit_even_at_15_percent_is_refused(
    relighting: FakeModel, job: Job
) -> None:
    answering(relighting, tinted(1.0))
    picture = pasted_picture()

    out, words = relit(picture, job=job)

    assert np.array_equal(out, picture)
    assert words.startswith(NOT_RELIT + "refused by the tint test: ")
    assert "with 15% of the relight's colour change kept" in words
    (notice,) = said(job, "new_place_relight_dropped")
    assert "refused by the tint test" in notice


def test_the_outline_test_keeps_a_relight_that_sits_on_the_products_edges() -> None:
    picture = pasted_picture()
    box = paste_relight.crop_for(laid_mask(), None)
    x0, y0, x1, y1 = box
    crop = picture[y0:y1, x0:x1]

    fit = paste_relight.outline_fit(crop, crop, laid_mask()[y0:y1, x0:x1])

    assert fit.kept
    assert fit.median <= fit.paste_median and fit.far <= fit.paste_far


def test_the_tint_of_a_neutral_change_is_near_zero() -> None:
    picture = pasted_picture()
    darker = (picture * 0.8).astype(np.uint8)

    assert abs(paste_relight.tint(picture, darker, laid_mask())) < 1.0


# A failed call (no retry anywhere)


def test_a_call_that_fails_keeps_the_plain_paste_and_is_not_asked_again(
    relighting: FakeModel, job: Job
) -> None:
    relighting.respond(PURPOSE, OutsideServiceDown("fal answered 503"))
    picture = pasted_picture()

    out, words = relit(picture, job=job)

    assert out is picture
    assert words == NOT_RELIT + "the relight model failed: fal answered 503"
    assert ModelCall.objects.filter(purpose=PURPOSE).count() == 1
    (notice,) = said(job, "new_place_relight_dropped")
    assert notice == (
        "starting picture: the pasted product was not relit, the plain paste was kept: "
        "the relight model failed: fal answered 503."
    )


def test_anything_else_that_raises_keeps_the_plain_paste(relighting: FakeModel) -> None:
    relighting.respond(PURPOSE, ValueError("odd answer"))
    picture = pasted_picture()

    out, words = relit(picture)

    assert out is picture
    assert words == NOT_RELIT + "the relight failed (ValueError: odd answer)"


def test_a_pause_before_the_call_stops_the_step(relighting: FakeModel) -> None:
    def paused(purpose: str) -> None:
        raise StoppedByPause("It stopped before its next paid request.")

    with checked_before_paid_work(paused), pytest.raises(StoppedByPause):
        relit(pasted_picture())

    assert relighting.relights_sent == []


def test_the_money_check_refuses_the_call_and_the_plain_paste_is_kept(
    relighting: FakeModel, job: Job
) -> None:
    relighting.respond(PURPOSE, RefusedForMoney("fal refused it for money (403)", service="fal"))
    picture = pasted_picture()

    out, words = relit(picture, job=job)

    assert out is picture
    assert words == NOT_RELIT + "the relight model failed: fal refused it for money (403)"
    assert said(job, "service_out_of_money")


# With a cover map (6.6)


def covered_map() -> np.ndarray:
    """A stand-in's cover: a patch of skin beside the product (0 to 1)."""
    covered = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.float32)
    x, y = PLACE
    covered[y - 120 : y + 260, x + 260 : x + 420] = 1.0
    return covered


def in_cover() -> np.ndarray:
    """The cover's inside, clear of its edge and of the product."""
    inside = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), bool)
    x, y = PLACE
    inside[y - 90 : y + 230, x + 290 : x + 390] = True
    return inside


def cover_in_sent() -> np.ndarray:
    x0, y0, x1, y1 = paste_relight.crop_for(laid_mask(), covered_map())
    crop = covered_map()[y0:y1, x0:x1]
    return cv2.resize(crop, paste_relight.SENT_SIZE, interpolation=cv2.INTER_NEAREST) > 0.5


def flat_cover_picture() -> np.ndarray:
    """The pasted picture whose covered patch is smooth, as the cover fills it."""
    picture = pasted_picture()
    picture[covered_map() > 0] = SKIN
    return picture


def with_cover(change: Callable[[np.ndarray, np.ndarray], np.ndarray]) -> Answer:
    """The product left as sent; the covered surface changed by `change(pixels, where)`."""

    def answer(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
        return change(sent.copy(), cover_in_sent() & ~product)

    return answer


def grainy(sent: np.ndarray, where: np.ndarray) -> np.ndarray:
    rng = np.random.default_rng(5)
    noise = rng.integers(-20, 21, sent.shape)
    out = sent.astype(np.int16)
    out[where] += noise[where]
    return np.clip(out, 0, 255).astype(np.uint8)


def broader_red(levels: int) -> Callable[[np.ndarray, np.ndarray], np.ndarray]:
    def change(sent: np.ndarray, where: np.ndarray) -> np.ndarray:
        out = sent.astype(np.int16)
        out[where, 2] += levels
        return np.clip(out, 0, 255).astype(np.uint8)

    return change


def test_the_covered_surface_takes_the_answers_grain(relighting: FakeModel) -> None:
    answering(relighting, with_cover(grainy), covered=covered_map())
    picture = flat_cover_picture()

    out, words = relit(picture, covered=covered_map())

    assert words == paste_relight.RELIT
    assert out[in_cover()].astype(np.float32).std(axis=0).min() > 4
    assert picture[in_cover()].astype(np.float32).std(axis=0).max() < 2


@pytest.mark.parametrize(("levels", "comes_through"), [(10, 0), (40, 26)])
def test_a_broad_difference_under_the_glow_limit_is_dropped_and_over_it_comes_through(
    relighting: FakeModel, levels: int, comes_through: int
) -> None:
    answering(relighting, with_cover(broader_red(levels)), covered=covered_map())
    picture = flat_cover_picture()

    out, _ = relit(picture, covered=covered_map())

    moved = out[in_cover()][:, 2].astype(np.float32).mean() - picture[in_cover()][:, 2].mean()
    assert moved == pytest.approx(comes_through, abs=2)


def test_the_products_pixels_are_the_same_with_or_without_the_map(relighting: FakeModel) -> None:
    answering(relighting, darker_and_warmer, covered=covered_map())
    picture = pasted_picture()

    with_map, _ = relit(picture, covered=covered_map())
    without, _ = relit(picture)

    # The cover lies inside the product's own crop, so both send the same crop.
    assert paste_relight.crop_for(laid_mask(), covered_map()) == paste_relight.crop_for(
        laid_mask(), None
    )
    product = laid_mask() > 0
    assert np.array_equal(with_map[product], without[product])


def test_a_tint_refusal_with_a_cover_map_gives_the_cover_only(
    relighting: FakeModel, job: Job
) -> None:
    def rose_and_grain(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
        return grainy(tinted(1.0)(sent, product), cover_in_sent() & ~product)

    answering(relighting, rose_and_grain, covered=covered_map())
    picture = flat_cover_picture()

    out, words = relit(picture, job=job, covered=covered_map())

    assert words.startswith(NOT_RELIT + "refused by the tint test: ")
    product = laid_mask() > 0
    assert np.array_equal(out[product], picture[product])
    assert out[in_cover()].astype(np.float32).std(axis=0).min() > 4
    (notice,) = said(job, "new_place_relight_dropped")
    assert notice.endswith("; the covered surface round it was taken from the relight's redraw.")
    assert "; the covered surface was taken from the relit crop" in notice


def test_an_outline_refusal_with_a_cover_map_gives_the_plain_paste_untouched(
    relighting: FakeModel, job: Job
) -> None:
    def moved_and_grain(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
        return grainy(moving(covered_map())(sent, product), cover_in_sent() & ~product)

    answering(relighting, moved_and_grain, covered=covered_map())
    picture = flat_cover_picture()

    out, words = relit(picture, job=job, covered=covered_map())

    assert words.startswith(NOT_RELIT + "refused by the outline test: ")
    assert np.array_equal(out, picture)
    (notice,) = said(job, "new_place_relight_dropped")
    assert "covered surface" not in notice


def test_a_drift_refusal_with_a_cover_map_gives_the_plain_paste_untouched(
    relighting: FakeModel, job: Job
) -> None:
    def sunset_and_grain(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
        return grainy(sunset(sent, product), cover_in_sent() & ~product)

    covered = covered_map()
    answering(relighting, sunset_and_grain, covered=covered)
    picture = flat_cover_picture()

    out, words = relit(picture, job=job, covered=covered)

    assert words.startswith(NOT_RELIT + "refused by the drift test: ")
    assert np.array_equal(out, picture)
    (notice,) = said(job, "new_place_relight_dropped")
    assert "covered surface" not in notice


# What the Producer is told

CHAT = pytest.mark.django_db(transaction=True)


@CHAT
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_pasted_starting_picture_tells_the_relit_line(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    settings.FAL_KEY = "fal-test-key"
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())
    fake_model.draws(PURPOSE, lambda pictures: pictures[0])

    _, answer = made(producer, fake_model, place_and_light=PLACE_AND_LIGHT)

    assert f"In this picture {paste_relight.RELIT}." in answer


@CHAT
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_pasted_starting_picture_whose_relight_was_refused_tells_the_plain_paste_was_kept(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    settings.FAL_KEY = "fal-test-key"
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())

    def moved_off(pictures: Sequence[bytes]) -> bytes:
        # The product redrawn far from where it was pasted.
        return encoded(np.roll(decoded(pictures[0]), 600, axis=1))

    fake_model.draws(PURPOSE, moved_off)

    _, answer = made(producer, fake_model, place_and_light=PLACE_AND_LIGHT)

    assert f"In this picture {NOT_RELIT}refused by the outline test: " in answer
    assert paste_relight.RELIT not in answer
