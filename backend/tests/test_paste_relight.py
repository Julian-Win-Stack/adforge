"""Seam C (spec #1640 part 6): the real product, pasted into a drawn picture, relit once by a
picture model to the picture's light. Code takes back only the product and a margin round it,
and keeps the relight only when the product's outline did not move and its colour did not
shift; otherwise the plain paste stays. The picture model is faked at the gateway: a test's
drawing gets the crop sent and gives back the answer."""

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
# The bar on the product, and a strong yellow one for the tint test.
BAR_BOTTOM = 40
YELLOW = (20, 170, 185)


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


def pasted_picture(bar: tuple[int, int, int] = (60, 60, 60)) -> np.ndarray:
    """A drawn scene with the plain paste of the product in it: silver with a bar (dark grey
    unless told)."""
    rng = np.random.default_rng(3)
    scene = np.empty((FRAME_HEIGHT, FRAME_WIDTH, 3), np.uint8)
    scene[:] = SKIN
    scene = np.clip(scene + rng.integers(-3, 4, scene.shape), 0, 255).astype(np.uint8)
    mask = laid_mask() > 0
    product = np.empty_like(scene)
    product[:] = SILVER
    x, y = PLACE
    product[y + 20 : y + BAR_BOTTOM, x + 30 : x + 210] = bar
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


def bar_brightened(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
    """The product's bar (its top rows) brightened a lot, so it is its brightest part: a yellow
    bar brightened moves the colour the tint test measures, though no colour is taken."""
    rows = np.nonzero(product.any(axis=1))[0]
    bar = product.copy()
    sent_bar = round((BAR_BOTTOM + 4) * paste_relight.SENT_SIZE[1] / crop_tall())
    bar[rows.min() + sent_bar :] = False
    lab = cv2.cvtColor(sent, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab[bar, 0] += 60
    out = sent.copy()
    out[bar] = cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)[bar]
    return out


def crop_tall(covered: np.ndarray | None = None) -> int:
    _, y0, _, y1 = paste_relight.crop_for(laid_mask(), covered)
    return y1 - y0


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
        "belongs in this photo: the same light as falls on everything around it, with "
        "reflections of the colours around it where its surface is shiny, and a natural soft "
        "contact shadow where it rests or touches. Do NOT change the product's shape, outline, "
        "size, position, angle or design. Do not change anything else in the photo."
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


# The outline test (6.4) and the tint test (6.5)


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


def test_a_rose_tint_of_the_whole_product_is_not_taken_and_the_relight_is_kept(
    relighting: FakeModel, job: Job
) -> None:
    # Before part 9 of spec #1688 the rose was softened until the tint test passed; now none of
    # the relight's colour is taken on the product, so its colour stays the photo's.
    answering(relighting, tinted(1.0))
    picture = pasted_picture()

    out, words = relit(picture, job=job)

    assert words == paste_relight.RELIT
    assert abs(paste_relight.tint(picture, out, laid_mask())) < 1.0
    (notice,) = said(job, "new_place_relit")
    assert "with 0% of the relight's colour change kept" in notice


def test_brightening_a_strongly_coloured_part_is_still_refused_by_the_tint_test(
    relighting: FakeModel, job: Job
) -> None:
    answering(relighting, bar_brightened)
    picture = pasted_picture(bar=YELLOW)

    out, words = relit(picture, job=job)

    assert np.array_equal(out, picture)
    assert words.startswith(NOT_RELIT + "refused by the tint test: ")
    assert "with 0% of the relight's colour change kept" in words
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


# Brightness only on the product (spec #1688 part 9)


def product_inside(pixels: int) -> np.ndarray:
    """The product less `pixels` round its outer and inner outline."""
    return np.asarray(cv2.erode(laid_mask(), np.ones((2 * pixels + 1,) * 2, np.uint8)) > 0)


def left_half() -> np.ndarray:
    half = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), bool)
    half[:, : PLACE[0] + PRODUCT_W // 2] = True
    return half


def fine(pixels: np.ndarray) -> np.ndarray:
    """The grain of a picture's grey: itself less its blur."""
    grey = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return np.asarray(grey - cv2.GaussianBlur(grey, (0, 0), 3.0), np.float32)


def checked_picture() -> np.ndarray:
    """The pasted picture with fine print on the product: a 2 px checkerboard."""
    picture = pasted_picture()
    ys, xs = np.indices((FRAME_HEIGHT, FRAME_WIDTH))
    board = ((ys // 2 + xs // 2) % 2).astype(bool)
    mask = laid_mask() > 0
    picture[mask & board] = (140, 140, 140)
    picture[mask & ~board] = (200, 200, 200)
    return picture


def left_brighter_and_redrawn(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
    """The product's left half 20 levels brighter, its print redrawn as other grain."""
    out = sent.astype(np.int16)
    left = product.copy()
    columns = np.nonzero(product.any(axis=0))[0]
    left[:, (columns.min() + columns.max()) // 2 :] = False
    rng = np.random.default_rng(8)
    out[left] = 170 + 20 + rng.integers(-30, 31, (int(left.sum()), 1))
    return np.clip(out, 0, 255).astype(np.uint8)


def bluer_and_brighter(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
    """The product 10 Lab points toward blue and 20 levels brighter."""
    lab = cv2.cvtColor(sent, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab[product, 0] += 20
    lab[product, 2] -= 10
    out = sent.copy()
    out[product] = cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)[product]
    return out


def test_a_relight_that_redraws_the_print_gives_back_the_photos_print_with_its_light(
    relighting: FakeModel,
) -> None:
    answering(relighting, left_brighter_and_redrawn)
    picture = checked_picture()

    out, words = relit(picture)

    assert words == paste_relight.RELIT
    inside = product_inside(6)
    # The print is the paste's: its grain, contrast and phase, not the answer's.
    print_left = (
        inside
        & left_half()
        & ~cv2.dilate((~left_half()).astype(np.uint8), np.ones((1, 61), np.uint8)).astype(bool)
    )
    assert np.abs(fine(out)[inside] - fine(picture)[inside]).mean() < 2.0
    assert np.corrcoef(fine(out)[print_left], fine(picture)[print_left])[0, 1] > 0.95
    # And the left half took the answer's brightness.
    grey_out = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY).astype(np.float32)
    grey_in = cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY).astype(np.float32)
    assert grey_out[print_left].mean() - grey_in[print_left].mean() == pytest.approx(20, abs=4)
    right = (
        inside
        & ~left_half()
        & ~cv2.dilate(left_half().astype(np.uint8), np.ones((1, 61), np.uint8)).astype(bool)
    )
    assert abs(grey_out[right].mean() - grey_in[right].mean()) < 3


def test_a_colour_shift_on_the_product_is_not_taken_and_a_brightness_change_is() -> None:
    picture = pasted_picture()
    box = paste_relight.crop_for(laid_mask(), None)
    x0, y0, x1, y1 = box
    crop = picture[y0:y1, x0:x1]
    answer = bluer_and_brighter(crop, laid_mask()[y0:y1, x0:x1] > 0)

    made = paste_relight.take_back(picture, laid_mask(), box, answer)

    inside = product_inside(4)
    before = cv2.cvtColor(picture, cv2.COLOR_BGR2LAB)[inside].astype(np.float32)
    after = cv2.cvtColor(made.pixels, cv2.COLOR_BGR2LAB)[inside].astype(np.float32)
    assert after[:, 1].mean() == pytest.approx(before[:, 1].mean(), abs=1)
    assert after[:, 2].mean() == pytest.approx(before[:, 2].mean(), abs=1)
    assert after[:, 0].mean() > before[:, 0].mean() + 15
    assert made.colour == 0
    # Off the product the answer is as it was, so as before this change the picture's own stays
    # (within the 1 level the feathered mix rounds away).
    outside = farther_than(1) & ~farther_than(3 * margin())
    moved = np.abs(made.pixels[outside].astype(np.int16) - picture[outside])
    assert moved.max() <= 1


def test_a_strongly_brightened_product_does_not_light_the_scene_at_its_edge() -> None:
    picture = pasted_picture()
    box = paste_relight.crop_for(laid_mask(), None)
    x0, y0, x1, y1 = box
    product = laid_mask()[y0:y1, x0:x1] > 0
    lab = cv2.cvtColor(picture[y0:y1, x0:x1], cv2.COLOR_BGR2LAB).astype(np.float32)
    lab[product, 0] += 60
    answer = picture[y0:y1, x0:x1].copy()
    answer[product] = cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)[
        product
    ]

    made = paste_relight.take_back(picture, laid_mask(), box, answer)

    edge = farther_than(0) & ~farther_than(4)
    assert (made.pixels[edge].astype(np.int16) <= picture[edge].astype(np.int16) + 1).all()


def test_the_broad_change_takes_nothing_from_outside_the_product() -> None:
    inside = np.zeros((200, 200), bool)
    inside[50:150, 50:150] = True
    change = np.zeros((200, 200, 3), np.float32)
    change[~inside] = 100

    broad = paste_relight._broad_change(change, inside, 7.0)

    assert np.abs(broad[50:150, 50]).max() < 0.5
    assert np.abs(broad[inside]).max() < 0.5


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


def flat_cover_picture(bar: tuple[int, int, int] = (60, 60, 60)) -> np.ndarray:
    """The pasted picture whose covered patch is smooth, as the cover fills it."""
    picture = pasted_picture(bar)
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
    # A rose tint no longer reaches the product (spec #1688 part 9: brightness only), so the
    # tint refusal comes from a strongly coloured bar brightened into the product's highlights.
    def bright_bar_and_grain(sent: np.ndarray, product: np.ndarray) -> np.ndarray:
        return grainy(bar_brightened(sent, product), cover_in_sent() & ~product)

    answering(relighting, bright_bar_and_grain, covered=covered_map())
    picture = flat_cover_picture(YELLOW)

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
