"""What lies on the pasted product stays as drawn, and a hand that holds it (spec #1688 parts
8 and 17).

The picture model is faked by a drawing made here from the canvas it is sent: a smooth place
around the canvas's own copy of the product (a busy print), with wool, a rim or a hand painted
on. The wool is the print faded, so close to it that the paste alone would cover it. The vision
model that names what lies on the product is faked at the gateway by `names` (nothing, unless a
test says). SAM 3 is faked at the gateway by `seen`: it traces the wool where the picture is
faintly busy, a hand by its flat colour, and for any other words marks some other object, far
from the product. The hand fix's picture is faked by a drawing made from the pasted picture it is
sent."""

import io
import logging
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import cv2
import numpy as np
import PIL.Image
import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.pause import StoppedByPause
from agents.scene_agent import new_place_photo
from gateway import catalog
from gateway.fake import SEE, FakeModel
from gateway.models import ModelCall
from jobs import hand_front, new_place, notices
from jobs.models import ProducedItem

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
# A word of the print the hand fix's answer gets wrong.
SLIP = (250, 20, 250)
WOOL_WORDS = "green wool"
NAME = hand_front.NAME_PURPOSE


@pytest.fixture
def looking(settings: Settings, fake_model: FakeModel) -> FakeModel:
    """fal is set up, the relight is off (so the paste's pixels stay the photo's), SAM 3 traces
    wool and hands by their colours, and the vision model names nothing on the product."""
    settings.FAL_KEY = "fal-test-key"
    settings.RELIGHT = False
    fake_model.sees(seen)
    names(fake_model)
    return fake_model


def names(fake_model: FakeModel, *named: str) -> None:
    """The vision model names `named` on the product in every picture it is asked about."""
    fake_model.answer_unscripted(NAME, lambda _: named_answer(*named))


def named_answer(*named: str) -> dict[str, Any]:
    return {
        "product_box": [10, 10, 100, 100],
        "on_product": [{"name": each, "box": [0, 0, 10, 10]} for each in named],
    }


def seen(picture: bytes, prompt: str) -> list[bytes]:
    pixels = decoded(picture).astype(np.float32)
    if prompt == hand_front.HAND:
        near = np.zeros(pixels.shape[:2], bool)
        for colour in (SKIN, FIXED_HAND):
            near |= np.abs(pixels - np.array(colour)).max(axis=2) < 40
        # Whole hands only, not a print's stray pixels of the same colour.
        mask = cv2.morphologyEx(near.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    elif prompt == WOOL_WORDS:
        grey = pixels.mean(axis=2)
        mean = cv2.blur(grey, (7, 7))
        spread = np.sqrt(np.maximum(cv2.blur(grey * grey, (7, 7)) - mean * mean, 0))
        # The faded print: busier than the smooth place, calmer than the full print.
        faint = ((spread > 4) & (spread < 20)).astype(np.uint8)
        mask = cv2.morphologyEx(faint, cv2.MORPH_OPEN, np.ones((15, 15), np.uint8))
    else:
        # Some other object with that name, far from the product.
        mask = np.zeros(pixels.shape[:2], np.uint8)
        mask[20:120, 20:120] = 1
    return [encoded(np.repeat((mask * 255)[..., None], 3, axis=2))] if mask.any() else []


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
    """The drawing around the canvas, with `paint` on the product: "wool" (its own print faded)
    from its middle out past its right edge, and a fine grain on the rest of the copy, so the
    copy is not the photo; a thin "rim" just inside its outline; or a "hand" (skin) reaching up
    onto its bottom edge. Each drawing is kept in `drawn` when given."""

    def draw(pictures: Sequence[bytes]) -> bytes:
        canvas = decoded(pictures[0])
        drawing = decoded(drawn_around(pictures[:1])).copy()
        left, top, right, bottom = product_box(canvas)
        middle_x, middle_y = (left + right) // 2, (top + bottom) // 2
        if paint == "wool":
            copy = drawing[top:bottom, left:right].astype(np.int16)
            grain = np.random.default_rng(5).integers(-12, 13, size=copy.shape)
            drawing[top:bottom, left:right] = np.clip(copy + grain, 0, 255).astype(np.uint8)
            wool = (slice(middle_y - 60, middle_y + 60), slice(middle_x - 60, right + 60))
            drawing[wool] = (drawing[wool].astype(np.int16) // 3 + 80).astype(np.uint8)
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


def body_box(picture: object) -> tuple[int, int, int, int]:
    form = picture.sent["form"]  # type: ignore[attr-defined]
    left, top, right, bottom = form["body_box"]
    return int(left), int(top), int(right), int(bottom)


def purposes() -> list[str]:
    return list(ModelCall.objects.order_by("pk").values_list("purpose", flat=True))


def wool_spread(pixels: np.ndarray, middle_x: int, middle_y: int) -> float:
    """How busy the picture is under the wool's middle: the faded print, or the full one."""
    return float(pixels[middle_y - 40 : middle_y + 40, middle_x - 40 : middle_x + 40].std())


def is_colour(pixel: np.ndarray, colour: tuple[int, int, int]) -> bool:
    return bool(np.abs(pixel.astype(np.int16) - np.array(colour)).max() < 30)


# --- what lies on the product (17.1 to 17.4) ----------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_what_the_vision_model_names_keeps_the_drawing_also_at_the_products_outline(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    drawn: list[np.ndarray] = []
    looking.draws(new_place.PURPOSE, painted("wool", drawn))  # type: ignore[arg-type]
    names(looking, WOOL_WORDS)

    with caplog.at_level(logging.INFO, logger=new_place.__name__):
        made_alone(producer, looking, place_and_light=PLACE)

    picture = starting_picture()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    middle_x, middle_y = (left + right) // 2, (top + bottom) // 2
    (drawing,) = drawn
    # The wool the drawing laid on the product stays, also where it reaches the outline...
    assert wool_spread(pixels, middle_x, middle_y) < 25
    edge = (slice(middle_y - 30, middle_y + 30), slice(right - 12, right - 1))
    assert np.abs(pixels[edge] - drawing[edge].astype(np.int16)).mean() < 3
    # ...and the product around it is the photo's print, not the grained copy put back.
    around = (slice(middle_y - 150, middle_y - 80), slice(middle_x - 150, middle_x + 150))
    assert pixels[around].std() > 40
    assert np.abs(pixels[around] - drawing[around].astype(np.int16)).mean() > 4
    # Only the named thing is traced: never the product's name, and no hand (no people).
    assert [prompt for prompt, _ in looking.looks_sent] == [WOOL_WORDS]
    # One naming call, on the vision model, with the photo and the drawing at their sizes.
    (call,) = ModelCall.objects.filter(purpose=NAME)
    assert call.model == "gpt-6.2-sol"
    assert call.tool_call is not None
    (asked,) = [each for each in looking.asked if each.purpose == NAME]
    assert asked.instructions == hand_front.NAME_INSTRUCTIONS
    photo, shown = asked.images
    assert (photo.label, shown.label) == ("Image 1", "Image 2")
    assert photo.media_type == shown.media_type == "image/jpeg"
    with PIL.Image.open(io.BytesIO(photo.data)) as opened:
        assert opened.size == (1024, 1024)
    with PIL.Image.open(io.BytesIO(shown.data)) as opened:
        assert opened.size == (540, 960)
    assert "named on the product: green wool" in caplog.text


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_two_named_things_are_traced_each_in_its_thread_and_kept_where_on_the_product(
    producer: ScriptedProducer, looking: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    drawn: list[np.ndarray] = []
    looking.draws(new_place.PURPOSE, painted("wool", drawn))  # type: ignore[arg-type]
    # The cup is some other object far from the product: off the product, it is not put back.
    names(looking, WOOL_WORDS, "cup")

    made_alone(producer, looking, place_and_light=PLACE)

    picture = starting_picture()
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    assert wool_spread(pixels, (left + right) // 2, (top + bottom) // 2) < 25
    assert sorted(prompt for prompt, _ in looking.looks_sent) == ["cup", WOOL_WORDS]
    assert purposes().count(hand_front.SEE_PURPOSE) == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_nothing_named_pastes_the_photo_up_to_the_outline_and_traces_nothing(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("rim"))  # type: ignore[arg-type]

    with caplog.at_level(logging.INFO, logger=new_place.__name__):
        made_alone(producer, looking, place_and_light=PLACE)

    picture = starting_picture()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    middle_y = (top + bottom) // 2
    rim = pixels[middle_y - 100 : middle_y + 100, left + 5]
    assert (np.abs(rim - RIM).max(axis=1) > 60).mean() > 0.9
    assert looking.looks_sent == []
    assert purposes().count(NAME) == 1
    assert "named on the product: nothing" in caplog.text


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_failed_naming_call_still_pastes_the_picture_and_is_recorded(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("wool"))  # type: ignore[arg-type]
    looking.respond(NAME, RuntimeError("vision is down"))

    made_alone(producer, looking, place_and_light=PLACE)

    picture = starting_picture()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    # Taken as nothing lying on it: the photo's print is pasted over the wool.
    assert wool_spread(pixels, (left + right) // 2, (top + bottom) // 2) > 40
    assert looking.looks_sent == []
    [(level, text)] = recorded(api, session_id, kind=notices.ON_PRODUCT_NOT_SEEN.name)
    assert level == "problem"
    assert text == (
        "Scene 1: code couldn't look for what lies on the pasted product (RuntimeError: "
        "vision is down), so the paste went on as if nothing does."
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_failed_tracing_call_still_pastes_the_picture_and_is_recorded(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("wool"))  # type: ignore[arg-type]
    names(looking, WOOL_WORDS)
    looking.respond(SEE, RuntimeError("fal is down"))

    made_alone(producer, looking, place_and_light=PLACE)

    picture = starting_picture()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    assert wool_spread(pixels, (left + right) // 2, (top + bottom) // 2) > 40
    [(_, text)] = recorded(api, session_id, kind=notices.ON_PRODUCT_NOT_SEEN.name)
    assert "(RuntimeError: fal is down)" in text


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_failed_naming_call_in_a_scene_with_people_still_keeps_the_drawn_hand(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    looking.draws(hand_front.FIX_PURPOSE, product_redrawn)
    looking.respond(NAME, RuntimeError("vision is down"))

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    picture = picture_of()
    assert new_place_photo.holds_paste(picture)
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    # The hand fix wasn't kept; the drawn hand on the product's bottom edge is put back.
    assert is_colour(pixels[bottom - 15, (left + right) // 2], SKIN)
    assert len(recorded(api, session_id, kind=notices.ON_PRODUCT_NOT_SEEN.name)) == 1
    assert len(recorded(api, session_id, kind=notices.HAND_FIX_NOT_KEPT.name)) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_fal_down_in_a_scene_with_people_is_recorded_once(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    names(looking, "hand")
    looking.respond(SEE, RuntimeError("fal is down"), RuntimeError("fal is down"))

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    assert new_place_photo.holds_paste(picture_of())
    assert len(recorded(api, session_id, kind=notices.ON_PRODUCT_NOT_SEEN.name)) == 1
    assert not ModelCall.objects.filter(purpose=hand_front.FIX_PURPOSE).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_with_no_fal_key_nothing_is_named_or_looked_for_and_nothing_said(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    settings: Settings,
    api: APIClient,
    session_id: str,
) -> None:
    settings.FAL_KEY = ""
    plain_photo_in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("wool"))  # type: ignore[arg-type]

    made_alone(producer, looking, place_and_light=PLACE)

    assert new_place_photo.holds_paste(starting_picture())
    assert looking.looks_sent == []
    assert NAME not in purposes()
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
    # The drawing is named and looked in for hands, the answer the same again.
    assert purposes().count(NAME) == 2
    assert [prompt for prompt, _ in looking.looks_sent] == ["hand", "hand"]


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
    assert [prompt for prompt, _ in looking.looks_sent] == ["hand"]
    assert not ModelCall.objects.filter(purpose=hand_front.FIX_PURPOSE).exists()


def print_slipped(pictures: Sequence[bytes]) -> bytes:
    """The hand fix's answer with the hand redrawn and one word of the product's print redrawn
    wrong: a small patch near the product's top, small enough that it still lines up."""
    answer = decoded(hand_fixed(pictures)).copy()
    hand = np.abs(answer.astype(np.int16) - np.array(FIXED_HAND)).max(axis=2) < 40
    ys, xs = np.nonzero(hand)
    middle_x = int(xs.mean())
    top = int(ys.min()) - 120
    answer[top : top + 30, middle_x - 20 : middle_x + 20] = SLIP
    return encoded(answer)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_hand_fix_that_redraws_the_print_keeps_the_hand_and_the_pasted_print(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    looking.draws(hand_front.FIX_PURPOSE, print_slipped)
    names(looking, "hand")

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    picture = picture_of()
    assert recorded(api, session_id, kind=notices.HAND_FIX_NOT_KEPT.name) == []
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    middle_x = (left + right) // 2
    # The answer's hand...
    assert is_colour(pixels[bottom + 120, middle_x], FIXED_HAND)
    # ...and, everywhere else on the product, the pasted print: never the slipped word.
    slip = np.abs(pixels - np.array(SLIP)).max(axis=2) < 40
    assert not slip[top:bottom, left:right].any()
    # The product's name is never asked; each picture is asked for "hand" once.
    assert [prompt for prompt, _ in looking.looks_sent] == ["hand", "hand"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_failed_naming_call_in_the_hand_fix_keeps_the_pasted_picture(
    producer: ScriptedProducer,
    looking: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, looking, product_page_url, plain_photo())
    looking.draws(new_place.PURPOSE, painted("hand"))  # type: ignore[arg-type]
    looking.draws(hand_front.FIX_PURPOSE, hand_fixed)
    looking.respond(NAME, named_answer(), RuntimeError("vision is down"))

    made_in_scene(producer, looking, place_and_light=NECK, **ON)

    picture = picture_of()
    pixels = decoded(file_store.read(picture.file)).astype(np.int16)
    left, top, right, bottom = body_box(picture)
    # The pasted picture stands: the drawn hand, not the answer's.
    assert is_colour(pixels[bottom + 120, (left + right) // 2], SKIN)
    [(level, text)] = recorded(api, session_id, kind=notices.HAND_FIX_NOT_KEPT.name)
    assert level == "info"
    assert text == (
        "Scene 1: The hand fix wasn't kept, the pasted picture was: code couldn't look for "
        "what lies on the product (RuntimeError: vision is down)"
    )
    assert recorded(api, session_id, kind=notices.ON_PRODUCT_NOT_SEEN.name) == []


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


def test_the_names_are_cleaned_and_every_word_for_a_hand_becomes_hand() -> None:
    long = "x" * 70
    assert hand_front.clean_names(
        ["Hands", "  green   wool ", "a hand", "", "left hand", "green wool", "FINGERS", long]
    ) == ["hand", "green wool", "left hand", "x" * 60]


@pytest.mark.django_db
def test_no_names_trace_nothing(fake_model: FakeModel) -> None:
    scene = np.zeros((100, 100, 3), np.uint8)
    mask = hand_front.things_mask(None, scene, [])
    assert mask.shape == (100, 100) and not mask.any()
    assert fake_model.looks_sent == []


@pytest.mark.django_db
def test_the_named_things_are_traced_together_and_grown(fake_model: FakeModel) -> None:
    def thing_at(prompt: str) -> list[bytes]:
        mask = np.zeros((100, 100, 3), np.uint8)
        left = 10 if prompt == "cup" else 60
        mask[40:50, left : left + 10] = 255
        return [encoded(mask)]

    fake_model.sees(lambda _, prompt: thing_at(prompt))
    scene = np.zeros((100, 100, 3), np.uint8)
    mask = hand_front.things_mask(None, scene, ["cup", "cloth"])
    assert mask[45, 15] == 255 and mask[45, 65] == 255
    # Grown by 3 px each way (7 x 7), no more.
    assert mask[37, 15] == 255 and mask[36, 15] == 0
    assert sorted(prompt for prompt, _ in fake_model.looks_sent) == ["cloth", "cup"]


@pytest.mark.django_db
def test_a_trace_that_fails_keeps_the_others_and_none_is_asked_again(
    fake_model: FakeModel,
) -> None:
    def thing(_: bytes, prompt: str) -> list[bytes]:
        if prompt == "cup":
            raise RuntimeError("fal is down")
        return [encoded(np.full((100, 100, 3), 255, np.uint8))]

    fake_model.sees(thing)
    scene = np.zeros((100, 100, 3), np.uint8)
    seen: dict[str, np.ndarray] = {}
    with pytest.raises(RuntimeError, match="fal is down"):
        hand_front.things_mask(None, scene, ["hand", "cup"], seen)
    assert list(seen) == ["hand"]
    hand_front.hand_at_product(None, scene, square_place(100, 40), seen)
    assert [prompt for prompt, _ in fake_model.looks_sent] == ["hand", "cup"]


def square_place(size: int = 400, side: int = 200) -> np.ndarray:
    place = np.zeros((size, size), np.uint8)
    start = (size - side) // 2
    place[start : start + side, start : start + side] = 255
    return place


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


def test_the_three_purposes_are_in_the_catalogue_with_their_models_and_prices() -> None:
    assert catalog.MODEL_FOR_PURPOSE[hand_front.SEE_PURPOSE] == "fal-ai/sam-3/image"
    assert catalog.MODEL_FOR_PURPOSE[hand_front.FIX_PURPOSE] == "gpt-image-2.5-sunburst"
    assert catalog.MODEL_FOR_PURPOSE[NAME] == "gpt-6.2-sol"
    assert catalog.MODEL_FOR_PURPOSE[NAME] != catalog.MODEL_FOR_PURPOSE["produce"]
    assert catalog.cost_usd("gpt-6.2-sol", 1000, 100) > 0
    assert catalog.see_cost_usd("fal-ai/sam-3/image") == Decimal("0.005")
    assert catalog.SLOW_ANSWER_SECONDS[hand_front.SEE_PURPOSE] == 300


def test_the_two_notice_kinds_are_for_the_developer() -> None:
    assert notices.HAND_FIX_NOT_KEPT.name == "hand_fix_not_kept"
    assert not notices.HAND_FIX_NOT_KEPT.for_owner and not notices.HAND_FIX_NOT_KEPT.failure
    assert notices.ON_PRODUCT_NOT_SEEN.name == "on_product_not_seen"
    assert not notices.ON_PRODUCT_NOT_SEEN.for_owner and notices.ON_PRODUCT_NOT_SEEN.failure
