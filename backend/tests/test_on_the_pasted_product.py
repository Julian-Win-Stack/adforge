"""What lies on the pasted product stays as drawn, and a hand that holds it (spec #1688 part 8).

The picture model is faked by a drawing made here from the canvas it is sent: a smooth place
around the canvas's own copy of the product (a busy print), with a flat patch or a hand painted
on. SAM 3 is faked at the gateway by `sees`: it sees the product where the picture is busy (the
print) and a hand where the picture is a hand's flat colour. The hand fix's picture is faked by
a drawing made from the pasted picture it is sent."""

import io
from collections.abc import Sequence
from decimal import Decimal

import cv2
import numpy as np
import PIL.Image
import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.pause import StoppedByPause
from agents.scene_agent import new_place_photo
from gateway.fake import SEE, FakeModel
from gateway.models import ModelCall
from jobs import hand_front, new_place, notices
from jobs.models import Job, ProducedItem

from .conftest import ScriptedProducer, recorded
from .test_real_product_in_scene import NECK, ON, in_chat, picture_of
from .test_real_product_in_scene import made as made_in_scene
from .test_use_shop_photo_new_place import (
    PLACE,
    drawn_around,
    plain_photo,
    plain_photo_in_chat,
    starting_picture,
)
from .test_use_shop_photo_new_place import made as made_alone

RIM = (230, 40, 200)
SKIN = (200, 150, 110)
FIXED_HAND = (90, 60, 220)


@pytest.fixture
def looking(settings: Settings, fake_model: FakeModel) -> FakeModel:
    """fal is set up, the relight is off (so the paste's pixels stay the photo's), and SAM 3
    sees the busy print as the product and a hand's flat colour as a hand."""
    settings.FAL_KEY = "fal-test-key"
    settings.RELIGHT = False
    fake_model.sees(seen)
    return fake_model


def seen(picture: bytes, prompt: str) -> list[bytes]:
    pixels = decoded(picture).astype(np.float32)
    if prompt == hand_front.HAND:
        near = [np.abs(pixels - np.array(colour)).max(axis=2) < 40 for colour in (SKIN, FIXED_HAND)]
        # Whole hands only, not a print's stray pixels of the same colour.
        mask = cv2.morphologyEx(
            (near[0] | near[1]).astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)
        ).astype(bool)
    else:
        grey = pixels.mean(axis=2)
        mean = cv2.blur(grey, (7, 7))
        spread = np.sqrt(np.maximum(cv2.blur(grey * grey, (7, 7)) - mean * mean, 0))
        # The full print is the product; a faded print laid on it is not.
        mask = spread > 20
    return (
        [encoded(np.repeat((mask.astype(np.uint8) * 255)[..., None], 3, axis=2))]
        if mask.any()
        else []
    )


def decoded(content: bytes) -> np.ndarray:
    with PIL.Image.open(io.BytesIO(content)) as opened:
        return np.asarray(opened.convert("RGB"))


def encoded(pixels: np.ndarray) -> bytes:
    out = io.BytesIO()
    PIL.Image.fromarray(np.ascontiguousarray(pixels, np.uint8)).save(out, format="PNG")
    return out.getvalue()


def product_box(canvas: np.ndarray) -> tuple[int, int, int, int]:
    """Left, top, right, bottom of the product laid on the canvas's grey."""
    laid = np.abs(canvas.astype(np.int16) - np.array(new_place.GREY)).max(axis=2) > 6
    ys, xs = np.nonzero(laid)
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def painted(paint: str, drawn: list[np.ndarray] | None = None) -> object:
    """The drawing around the canvas, with `paint` on the product: a "cloth" over its middle
    (its own print faded, so close to it that the paste alone would cover it) and a fine
    grain on the rest of the copy, so the copy is not the photo; a thin "rim" just inside its
    outline; or a "hand" (skin) reaching up onto its bottom edge. Each drawing is kept in
    `drawn` when given."""

    def draw(pictures: Sequence[bytes]) -> bytes:
        canvas = decoded(pictures[0])
        drawing = decoded(drawn_around(pictures[:1])).copy()
        left, top, right, bottom = product_box(canvas)
        middle_x, middle_y = (left + right) // 2, (top + bottom) // 2
        if paint == "cloth":
            copy = drawing[top:bottom, left:right].astype(np.int16)
            grain = np.random.default_rng(5).integers(-12, 13, size=copy.shape)
            drawing[top:bottom, left:right] = np.clip(copy + grain, 0, 255).astype(np.uint8)
            under = drawing[middle_y - 60 : middle_y + 60, middle_x - 60 : middle_x + 60]
            drawing[middle_y - 60 : middle_y + 60, middle_x - 60 : middle_x + 60] = (
                under.astype(np.int16) // 3 + 80
            ).astype(np.uint8)
        elif paint == "rim":
            inner = drawing[top + 9 : bottom - 9, left + 9 : right - 9].copy()
            drawing[top + 3 : bottom - 3, left + 3 : right - 3] = RIM
            drawing[top + 9 : bottom - 9, left + 9 : right - 9] = inner
        else:
            drawing[bottom - 40 : bottom + 200, middle_x - 70 : middle_x + 70] = SKIN
        if drawn is not None:
            drawn.append(drawing)
        return encoded(drawing)

    return draw


def cloth_spread(pixels: np.ndarray, middle_x: int, middle_y: int) -> float:
    """How busy the picture is under the cloth's middle: the faded print, or the full one."""
    return float(pixels[middle_y - 40 : middle_y + 40, middle_x - 40 : middle_x + 40].std())


def body_box(picture: object) -> tuple[int, int, int, int]:
    form = picture.sent["form"]  # type: ignore[attr-defined]
    left, top, right, bottom = form["body_box"]
    return int(left), int(top), int(right), int(bottom)


def purposes() -> list[str]:
    return list(ModelCall.objects.order_by("pk").values_list("purpose", flat=True))


# --- what lies on the product (8.2, 8.3) -------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_what_lies_on_the_product_keeps_the_drawings_pixels_and_the_rest_is_the_photos(
    producer: ScriptedProducer, looking: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    drawn: list[np.ndarray] = []
    looking.draws(new_place.PURPOSE, painted("cloth", drawn))  # type: ignore[arg-type]

    made_alone(producer, looking, place_and_light=PLACE)

    picture = starting_picture()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    middle_x, middle_y = (left + right) // 2, (top + bottom) // 2
    # The cloth the drawing laid on the product is the drawing's faded print...
    assert cloth_spread(pixels, middle_x, middle_y) < 25
    (drawing,) = drawn
    cloth = (slice(middle_y - 40, middle_y + 40), slice(middle_x - 40, middle_x + 40))
    assert np.abs(pixels[cloth] - drawing[cloth].astype(np.int16)).mean() < 3
    # ...and the product around it is the photo's print, not the grained copy put back.
    around = (slice(middle_y - 150, middle_y - 80), slice(middle_x - 150, middle_x + 150))
    assert pixels[around].std() > 40
    assert np.abs(pixels[around] - drawing[around].astype(np.int16)).mean() > 4
    # One look, for the product by its plain name only: the scene has no people.
    (look,) = looking.looks_sent
    assert look[0] == hand_front.plain_name(Job.objects.get().product.product_name)
    assert purposes().count(hand_front.SEE_PURPOSE) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_products_own_rim_is_not_put_back_the_photos_pixels_reach_its_outline(
    producer: ScriptedProducer, looking: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("rim"))  # type: ignore[arg-type]

    made_alone(producer, looking, place_and_light=PLACE)

    picture = starting_picture()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    middle_y = (top + bottom) // 2
    rim = pixels[middle_y - 100 : middle_y + 100, left + 5]
    assert (np.abs(rim - RIM).max(axis=1) > 60).mean() > 0.9


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_failed_look_still_pastes_the_picture_and_is_recorded(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("cloth"))  # type: ignore[arg-type]
    looking.respond(SEE, RuntimeError("fal is down"))

    made_alone(producer, looking, place_and_light=PLACE)

    picture = starting_picture()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    # Taken as nothing lying on it: the photo's full print is pasted over the cloth.
    assert cloth_spread(pixels, (left + right) // 2, (top + bottom) // 2) > 40
    [(level, text)] = recorded(api, session_id, kind=notices.ON_PRODUCT_NOT_SEEN.name)
    assert level == "problem"
    assert text == (
        "Scene 1: code couldn't look for what lies on the pasted product (RuntimeError: fal is "
        "down), so the paste went on as if nothing does."
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_failed_look_in_a_scene_with_people_is_not_asked_again_for_the_hands(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    looking.respond(SEE, RuntimeError("fal is down"))

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    assert new_place_photo.holds_paste(picture_of())
    assert len(looking.looks_sent) == 1
    assert len(recorded(api, session_id, kind=notices.ON_PRODUCT_NOT_SEEN.name)) == 1
    assert not ModelCall.objects.filter(purpose=hand_front.FIX_PURPOSE).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_with_no_fal_key_nothing_is_looked_for_and_nothing_said(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    settings: Settings,
    api: APIClient,
    session_id: str,
) -> None:
    settings.FAL_KEY = ""
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("cloth"))  # type: ignore[arg-type]

    made_alone(producer, looking, place_and_light=PLACE)

    assert new_place_photo.holds_paste(starting_picture())
    assert looking.looks_sent == []
    assert recorded(api, session_id, kind=notices.ON_PRODUCT_NOT_SEEN.name) == []


# --- the hand fix (8.4) ----------------------------------------------------------------


def hand_fixed(pictures: Sequence[bytes]) -> bytes:
    """The hand fix's answer: the pasted picture with the hand redrawn (its colour changed),
    the product left exactly where it is."""
    pasted = decoded(pictures[0]).copy()
    hand = np.abs(pasted.astype(np.int16) - np.array(SKIN)).max(axis=2) < 40
    pasted[hand] = FIXED_HAND
    return encoded(pasted)


def product_redrawn(pictures: Sequence[bytes]) -> bytes:
    """The hand fix's answer with the product changed past lining up: a new print everywhere."""
    height, width = decoded(pictures[0]).shape[:2]
    rng = np.random.default_rng(99)
    return encoded(rng.integers(40, 200, size=(height, width, 3), dtype=np.uint8))


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_hand_at_the_product_is_redrawn_and_the_photos_product_laid_back(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    looking.draws(hand_front.FIX_PURPOSE, hand_fixed)

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    picture = picture_of()
    assert new_place_photo.holds_paste(picture)
    (call,) = ModelCall.objects.filter(purpose=hand_front.FIX_PURPOSE)
    assert call.handoff["prompt"] == hand_front.FIX_PROMPT.format(scene=" ".join(NECK.split()))
    assert call.handoff["pictures"][1] == picture.sent["form"]["pasted_photo"]  # type: ignore[index]
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    middle_x = (left + right) // 2
    # The answer's hand, below the product...
    assert np.abs(pixels[bottom + 120, middle_x] - FIXED_HAND).max() < 30
    # ...and the photo's print on the product.
    assert (
        pixels[
            (top + bottom) // 2 - 50 : (top + bottom) // 2 + 50, middle_x - 50 : middle_x + 50
        ].std()
        > 20
    )
    assert recorded(api, session_id, kind=notices.HAND_FIX_NOT_KEPT.name) == []
    # The drawing is looked in for the product and for hands, the answer for both again.
    assert purposes().count(hand_front.SEE_PURPOSE) == 4


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_hand_fix_whose_product_changed_is_not_kept_and_recorded(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    looking.draws(hand_front.FIX_PURPOSE, product_redrawn)

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    picture = picture_of()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    middle_x = (left + right) // 2
    # The pasted picture stands: the drawn hand below the product, the photo's print on it.
    assert np.abs(pixels[bottom + 120, middle_x] - SKIN).max() < 30
    assert ModelCall.objects.filter(purpose=hand_front.FIX_PURPOSE).count() == 1
    [(level, text)] = recorded(api, session_id, kind=notices.HAND_FIX_NOT_KEPT.name)
    assert level == "info"
    assert text.startswith(
        "Scene 1: The hand fix wasn't kept, the pasted picture was: the hand fix's picture "
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_scene_without_a_hand_at_the_product_asks_no_hand_fix(
    producer: ScriptedProducer, looking: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    assert new_place_photo.holds_paste(picture_of())
    name = hand_front.plain_name(Job.objects.get().product.product_name)
    assert [prompt for prompt, _ in looking.looks_sent] == [name, "hand"]
    assert not ModelCall.objects.filter(purpose=hand_front.FIX_PURPOSE).exists()


def shifted(pictures: Sequence[bytes]) -> bytes:
    """The hand fix's answer with the whole picture moved 30 px right: the hand and the
    product with it, as a redrawn picture may come back."""
    return encoded(np.roll(decoded(pictures[0]), 30, axis=1))


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_hand_fix_answer_that_moved_the_product_lays_the_photo_where_the_answer_has_it(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    pasted: list[np.ndarray] = []

    def answer(pictures: Sequence[bytes]) -> bytes:
        pasted.append(decoded(pictures[0]).astype(np.int16))
        return shifted(pictures)

    looking.draws(hand_front.FIX_PURPOSE, answer)

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    picture = picture_of()
    assert recorded(api, session_id, kind=notices.HAND_FIX_NOT_KEPT.name) == []
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    (before,) = pasted
    left, top, right, bottom = body_box(picture)
    middle_x, middle_y = (left + right) // 2, (top + bottom) // 2
    # The pasted product, moved with the answer: 30 px right of where it was pasted.
    moved = before[middle_y - 50 : middle_y + 50, middle_x - 80 : middle_x + 20]
    there = pixels[middle_y - 50 : middle_y + 50, middle_x - 50 : middle_x + 50]
    assert np.abs(there - moved).mean() < 6


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_pause_during_the_hand_fix_stops_the_step_and_is_not_recorded_as_a_failure(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    looking.respond(hand_front.FIX_PURPOSE, StoppedByPause("the hand fix"))

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    assert recorded(api, session_id, kind=notices.HAND_FIX_NOT_KEPT.name) == []
    assert recorded(api, session_id, kind=notices.NEW_PLACE_STEP_FAILED.name) == []
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()


# --- pure logic ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "plain"),
    [
        ("Chili Crisp — Extra Hot", "Chili Crisp"),
        ("Chili Crisp – Extra Hot", "Chili Crisp"),
        ("Chili Crisp - Extra Hot", "Chili Crisp"),
        ("Chili Crisp | Shop", "Chili Crisp"),
        ("Chili Crisp (8 oz)", "Chili Crisp"),
        ("Chili Crisp, 8 oz", "Chili Crisp"),
        ("One two three four five six seven", "One two three four five"),
        ("", "product"),
        ("(8 oz)", "product"),
    ],
)
def test_the_plain_name_is_cut_at_its_first_tail_and_five_words(name: str, plain: str) -> None:
    assert hand_front.plain_name(name) == plain


def square_place(size: int = 400, side: int = 200) -> np.ndarray:
    place = np.zeros((size, size), np.uint8)
    start = (size - side) // 2
    place[start : start + side, start : start + side] = 255
    return place


def test_inside_product_drops_a_ring_round_the_outline_and_keeps_a_blob_in_the_middle() -> None:
    place = square_place()
    ring = np.asarray(cv2.subtract(place, cv2.erode(place, np.ones((7, 7), np.uint8))), np.uint8)
    assert hand_front.inside_product(ring, place) is None
    blob = ring.copy()
    blob[180:220, 180:220] = 255
    kept = hand_front.inside_product(blob, place)
    assert kept is not None
    assert kept[200, 200] == 255
    assert kept[100, 200] == 0


@pytest.mark.django_db
def test_a_hand_within_reach_comes_to_the_product_and_one_far_off_does_not(
    fake_model: FakeModel,
) -> None:
    place = square_place(1000, 200)  # 400 to 600; reach is 49 px

    def hand_at(left: int) -> list[bytes]:
        mask = np.zeros((1000, 1000, 3), np.uint8)
        mask[450:550, left : left + 30] = 255
        return [encoded(mask)]

    scene = np.zeros((1000, 1000, 3), np.uint8)
    fake_model.sees(lambda _, __: hand_at(630))
    near = hand_front.hand_at_product(None, scene, place)
    assert near is not None and near[500, 640] == 255
    fake_model.sees(lambda _, __: hand_at(700))
    assert hand_front.hand_at_product(None, scene, place) is None


@pytest.mark.django_db
def test_what_lies_on_the_product_counts_from_half_a_percent_of_its_place(
    fake_model: FakeModel,
) -> None:
    place = square_place(1000, 400)  # 160,000 px: 800 px is half a percent

    def seen_but(side: int) -> list[bytes]:
        mask = np.repeat(place[..., None], 3, axis=2).copy()
        mask[500 : 500 + side, 500 : 500 + side] = 0
        return [encoded(mask)]

    scene = np.zeros((1000, 1000, 3), np.uint8)
    fake_model.sees(lambda _, __: seen_but(20))  # 400 px
    assert hand_front.covered_mask(None, scene, place, "jar") is None
    fake_model.sees(lambda _, __: seen_but(40))  # 1,600 px
    covered = hand_front.covered_mask(None, scene, place, "jar")
    assert covered is not None and covered[520, 520] == 255
    fake_model.sees(lambda _, __: [])
    assert hand_front.covered_mask(None, scene, place, "jar") is None


def test_the_two_new_purposes_are_in_the_catalogue_with_their_models_and_prices() -> None:
    from gateway import catalog

    assert catalog.MODEL_FOR_PURPOSE[hand_front.SEE_PURPOSE] == "fal-ai/sam-3/image"
    assert catalog.MODEL_FOR_PURPOSE[hand_front.FIX_PURPOSE] == "gpt-image-2.5-sunburst"
    assert catalog.see_cost_usd("fal-ai/sam-3/image") == Decimal("0.005")
    assert catalog.SLOW_ANSWER_SECONDS[hand_front.SEE_PURPOSE] == 300


def test_the_two_new_notice_kinds_are_for_the_developer() -> None:
    assert notices.HAND_FIX_NOT_KEPT.name == "hand_fix_not_kept"
    assert not notices.HAND_FIX_NOT_KEPT.for_owner and not notices.HAND_FIX_NOT_KEPT.failure
    assert notices.ON_PRODUCT_NOT_SEEN.name == "on_product_not_seen"
    assert not notices.ON_PRODUCT_NOT_SEEN.for_owner and notices.ON_PRODUCT_NOT_SEEN.failure
