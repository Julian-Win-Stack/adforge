"""A starting picture holding the shop's real product (#1646; spec #1688 part 11): a shop photo
fitted to the frame is measured by the drawn-product finder and its answer tells the Producer the
video model's facts. It films unpinned whatever its size; only a tiny product small in the frame
is still refused an unpinned clip, by the tiny rule (ADR 0033). Through the chat, outside
services faked."""

from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.one_agent_filming import FILM_FIRST_LOOK_RULE, FilmScene
from agents.scene_agent import picture_check, small_in_frame
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import key_moment, notices, product_look
from jobs.models import Job, ProducedItem, Product, SceneStep
from jobs.picture_rules import SIDE_RULE
from jobs.tiny_product import VIDEO_FACT

from .conftest import ScriptedProducer, picture, recorded, results_of
from .test_close_frame_sharpening import EXTEND, _shop_photo_in_chat
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import recent_results

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

TURNING = small_in_frame.TURNING_FACT
SMALL_FACT = small_in_frame.SMALL_REAL_PRODUCT_FACT
CROP = {"scene": 1, "library_item": 2, "method": "crop"}
MOVEMENT = "The product rests where it is while the light shifts."
# The finder's box for the real product: 40% of the fitted picture's height.
FOUND = {"box": {"left": 0.3, "top": 0.3, "right": 0.7, "bottom": 0.7}}
# 2% of the fitted picture's height: small in the frame.
SMALL = {"box": {"left": 0.48, "top": 0.4, "right": 0.5, "bottom": 0.42}}
NOT_FOUND = {"box": {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}}


def test_the_facts_are_word_for_word() -> None:
    assert TURNING == (
        "Measured with the video model on pictures holding the shop's real product: a product "
        "that moves in the clip keeps its look when the clip also lands on an end picture "
        "holding the real product (make_end_picture pastes it back), facing the camera the same "
        "way as at the start: 0.7 to 1.4 px off in every frame measured. Words alone don't hold "
        "it: the same start with 'the label stays facing the camera' and no end picture turned "
        "the product away within 3 s. Time the move doesn't need gets a made-up move even with "
        "both pictures real (a brush flipped over in a 4 s clip and stayed flat in 3 s), so a "
        "clip no longer than the move between the two pictures needs holds best."
    )
    assert SMALL_FACT == (
        "This picture holds the shop's real product, small in the frame. The video model "
        "redraws a small product's small parts within a second unless the clip's last frame is "
        "pinned to a close picture made from the real product (end_picture, or show_close_frame "
        "with a push in): pinned, a still real product held in 14 of 16 clips; unpinned, a "
        "small pendant in 0 of 2."
    )
    assert small_in_frame.REFILM_FACT == (
        "The same film request gives the same clip (3 of 3 identical), so filming again "
        "unchanged gives the same result; a change in the length, the end picture or the move "
        "gives a new one."
    )
    assert not hasattr(small_in_frame, "REAL_PRODUCT_FILM_FACT")
    assert not hasattr(small_in_frame, "REAL_PRODUCT_REFUSAL")


def test_the_film_step_tells_the_refilm_fact_after_the_side_rule() -> None:
    told = FilmScene.__doc__ or ""
    assert told.count(small_in_frame.REFILM_FACT) == 1
    assert told.index(SIDE_RULE) < told.index(small_in_frame.REFILM_FACT)
    assert told.index(small_in_frame.REFILM_FACT) < told.index(FILM_FIRST_LOOK_RULE)


def test_the_ruling_the_producer_reads_leaves_out_the_real_product_mark() -> None:
    ruling = {
        "status": "passed",
        "real_product": True,
        "product_height_px": 700,
        "picture_height_px": 1920,
    }
    assert picture_check.told(ruling) == '{"status": "passed"}'


def finder(fake_model: FakeModel, found: dict[str, Any] | Exception) -> list[Any]:
    """The drawn-product finder's answer; the requests it got."""
    asked: list[Any] = []

    def answer(request: Any) -> dict[str, Any]:
        asked.append(request)
        if isinstance(found, BaseException):
            raise found
        return found

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, answer)
    return asked


def fitted(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    found: dict[str, Any] | Exception = FOUND,
    fit: dict[str, Any] = CROP,
) -> tuple[ProducedItem, str]:
    """Library photo 2 fitted (cropped by default) to start scene 1; the picture and the answer
    the Producer read."""
    _shop_photo_in_chat(producer, fake_model, link, picture(1200, 1600, (90, 110, 130)))
    finder(fake_model, found)
    producer.told("Use the shop photo for the scene.", ("use_shop_photo", fit), "Fitting.")
    if producer.steps.held:
        producer.steps.run_next()
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    return made, recent_results(fake_model)[-1].text


def filmed(producer: ScriptedProducer, **details: Any) -> str:
    producer.told("Film it.", film(product_movement=MOVEMENT, **details), "On it.")
    return results_of("film")[-1]


@pytest.fixture
def blocks(api: APIClient, session_id: str) -> Any:
    """The film refusals recorded for the chat, as (level, text)."""
    return lambda: recorded(api, session_id, kind=notices.TINY_FILM_BLOCKED.name)


@pytest.mark.parametrize("fit", [CROP, EXTEND], ids=["crop", "extend"])
def test_a_fitted_shop_photo_big_in_the_frame_is_measured_told_and_filmed_unpinned(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
    fit: dict[str, Any],
) -> None:
    made, answer = fitted(producer, fake_model, product_page_url, fit=fit)
    assert (made.sent or {})["form"]["how"] == ("cropped" if fit is CROP else "extended")
    ruling = made.ruling or {}
    assert ruling["real_product"] is True
    assert ruling["picture_height_px"] == 1920
    assert ruling["product_height_px"] == round(0.4 * 1920)
    # Told once, in words only: the mark and the heights stay out of the ruling it reads.
    assert answer.count(f" {TURNING}") == 1
    assert SMALL_FACT not in answer
    assert '"real_product"' not in answer and "product_height_px" not in answer
    assert VIDEO_FACT not in answer

    assert filmed(producer, move="action").startswith("Started filming")
    assert SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).count() == 1
    assert not blocks()


def test_a_real_product_small_in_the_frame_is_told_the_small_fact_and_filmed_unpinned(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
) -> None:
    _, answer = fitted(producer, fake_model, product_page_url, SMALL)
    assert answer.count(f" {SMALL_FACT} {TURNING}") == 1
    assert small_in_frame.HOW_TO_PIN not in answer and VIDEO_FACT not in answer

    assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()


def test_the_finder_is_asked_with_the_shop_photo_as_its_reference(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    made, _ = fitted(producer, fake_model, product_page_url)
    photo = Job.objects.get().product.library.get(number=2).file
    asked = [
        call
        for call in ModelCall.objects.filter(purpose=product_look.BOX_PURPOSE)
        if made.file in [image["key"] for image in call.images]
    ]
    assert asked
    assert photo in [image["key"] for image in asked[-1].images]


@pytest.mark.parametrize(
    "found", [NOT_FOUND, RuntimeError("the finder failed")], ids=["not found", "error"]
)
def test_a_fitted_photo_whose_product_is_not_found_is_kept_untold_and_filmed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
    found: dict[str, Any] | Exception,
    api: APIClient,
    session_id: str,
) -> None:
    made, answer = fitted(producer, fake_model, product_page_url, found)
    ruling = made.ruling or {}
    assert "real_product" not in ruling and "product_height_px" not in ruling
    assert TURNING not in answer
    # A failed find is recorded; not found is a plain answer, recorded by nothing.
    failures = recorded(api, session_id, kind=notices.REAL_PRODUCT_NOT_MEASURED.name)
    if isinstance(found, Exception):
        [(_, text)] = failures
        assert "Scene 1's fitted shop photo wasn't measured" in text
        assert "the finder failed" in text
    else:
        assert not failures

    assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()


def test_a_tiny_real_product_small_in_the_frame_is_told_both_and_refused_by_the_tiny_rule(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
    session_id: str,
) -> None:
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(1200, 1600, (9, 9, 9)))
    Product.objects.update(longest_side_mm=9)
    finder(fake_model, SMALL)
    producer.told("Use the shop photo for the scene.", ("use_shop_photo", CROP), "Fitting.")
    if producer.steps.held:
        producer.steps.run_next()
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    small = small_in_frame.of_tiny(Job.objects.get(), made.ruling)
    assert small is not None
    answer = recent_results(fake_model)[-1].text
    # Told before it is refused: the real product's facts, then the tiny line.
    told = f" {SMALL_FACT} {TURNING} {small.told()} {VIDEO_FACT} {small_in_frame.HOW_TO_PIN}"
    assert answer.count(told) == 1

    refused = filmed(producer, move="action")
    assert refused.startswith("Refused")
    assert small_in_frame.refusal(small) in refused
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
    assert fake_model.broll_clips_asked == []
    [(_, text)] = blocks()
    assert f"Chat {session_id}, scene 1: film call refused, product {small.product}" in text

    producer.told("Preview a close frame.", ("show_close_frame", {"scene": 1, "closeness": 2}), "")
    frame = ToolCall.objects.filter(tool="show_close_frame").latest("pk").pk
    assert filmed(producer, move="push in", close_frame=frame).startswith("Started filming")
    assert len(blocks()) == 1


def test_a_tiny_real_product_small_in_the_frame_is_filmed_with_the_setting_off(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    blocks: Any,
) -> None:
    settings.TINY_FILM_BLOCK = False
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(1200, 1600, (9, 9, 9)))
    Product.objects.update(longest_side_mm=9)
    finder(fake_model, SMALL)
    producer.told("Use the shop photo for the scene.", ("use_shop_photo", CROP), "Fitting.")
    if producer.steps.held:
        producer.steps.run_next()

    assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()


def test_an_archived_clip_replay_of_a_tiny_real_product_is_filmed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
) -> None:
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(1200, 1600, (9, 9, 9)))
    Product.objects.update(longest_side_mm=9)
    finder(fake_model, SMALL)
    producer.told("Use the shop photo for the scene.", ("use_shop_photo", CROP), "Fitting.")
    if producer.steps.held:
        producer.steps.run_next()

    with key_moment.replay_archived_clip():
        assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()
