"""A starting picture holding the shop's real product (#1646, spec #1640 parts 8.6 and 9): a shop
photo fitted to the frame is measured by the drawn-product finder, its answer tells the Producer
the video fact, and a film call with no pinned last frame is refused before anything is paid,
whatever the product's size. TINY_FILM_BLOCK=0 and an archived-clip replay film it. Through the
chat, outside services faked."""

from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.scene_agent import picture_check, small_in_frame
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import key_moment, notices, product_look
from jobs.models import Job, ProducedItem, Product, SceneStep
from jobs.tiny_product import VIDEO_FACT

from .conftest import ScriptedProducer, picture, recorded, results_of
from .test_close_frame_sharpening import EXTEND, _shop_photo_in_chat
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import recent_results
from .test_scene_end_pictures import end_picture

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

FACT = small_in_frame.REAL_PRODUCT_FILM_FACT
CROP = {"scene": 1, "library_item": 2, "method": "crop"}
MOVEMENT = "The product rests where it is while the light shifts."
# The finder's box for the real product: 40% of the fitted picture's height.
FOUND = {"box": {"left": 0.3, "top": 0.3, "right": 0.7, "bottom": 0.7}}
NOT_FOUND = {"box": {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}}


def test_the_fact_is_word_for_word() -> None:
    assert FACT == (
        "This picture holds the shop's real product. The video model redraws the product's "
        "small parts within a second unless the clip's last frame is pinned to a close picture "
        "made from the real product, so film it pinned: with end_picture, or with "
        "show_close_frame, its close_frame and a push in, the action kept small."
    )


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
def test_a_fitted_shop_photo_is_measured_told_and_refused_an_unpinned_clip(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
    session_id: str,
    fit: dict[str, Any],
) -> None:
    fact = (
        small_in_frame.cut_film_fact({small_in_frame.CUT_EDGES: ["left"]})
        if fit is EXTEND
        else FACT
    )
    if fit is EXTEND:
        # The left edge is cut, but this wide photo only needs bands above and below.
        fake_model.answer_unscripted(
            "mark_product_edges", lambda _: {"edges_cut": ["left"], "whole_product": False}
        )
    made, answer = fitted(producer, fake_model, product_page_url, fit=fit)
    assert (made.sent or {})["form"]["how"] == ("cropped" if fit is CROP else "extended")
    ruling = made.ruling or {}
    assert ruling["real_product"] is True
    assert ruling["picture_height_px"] == 1920
    assert ruling["product_height_px"] == round(0.4 * 1920)
    if fit is EXTEND:
        assert (made.sent or {})["form"][small_in_frame.CUT_EDGES] == ["left"]
    # Told once, in words only: the mark and the heights stay out of the ruling it reads.
    assert answer.count(fact) == 1
    assert '"real_product"' not in answer and "product_height_px" not in answer
    assert VIDEO_FACT not in answer

    refused = filmed(producer, move="action")

    assert refused.startswith("Refused")
    assert small_in_frame.REAL_PRODUCT_REFUSAL in refused
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
    assert fake_model.broll_clips_asked == []
    [(_, text)] = blocks()
    assert f"Chat {session_id}, scene 1:" in text
    assert "holds the shop's real product" in text
    assert f"768 of 1920 px tall in starting picture {made.pk}" in text
    assert "move action" in text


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
    assert FACT not in answer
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


def test_a_real_product_picture_with_an_end_picture_is_filmed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
) -> None:
    fitted(producer, fake_model, product_page_url)
    fake_model.draws("make_end_picture", lambda *_: picture(1080, 1920, (90, 110, 130)))
    producer.told("Make the end picture.", end_picture(), "Started.")
    producer.steps.run_next()
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)

    assert filmed(producer, end_picture=end.pk).startswith("Started filming")
    assert not blocks()


def test_a_cut_off_crop_is_told_not_refused_and_a_move_past_its_edge_is_counted(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
    api: APIClient,
    session_id: str,
) -> None:
    def edges(request: Any) -> dict[str, Any]:
        selected = Job.objects.get().product.library.get(number=2)
        cut = request.images[0].key == selected.file
        return {"edges_cut": ["top", "left"] if cut else [], "whole_product": not cut}

    fake_model.answer_unscripted("mark_product_edges", edges)
    made, answer = fitted(producer, fake_model, product_page_url, found=NOT_FOUND)
    print("\nPICTURE ANSWER:", answer)

    assert (made.sent or {})["form"][small_in_frame.CUT_EDGES] == ["top", "left"]
    assert small_in_frame.cut_film_fact(made.ruling) in answer
    assert "top and left edges" in answer
    # An unpinned action clip is still refused by the real-product rule, not the cut rule.
    action = filmed(producer, move="action")
    print("ACTION, NO END:", action)
    assert small_in_frame.REAL_PRODUCT_REFUSAL in action

    fake_model.draws("make_end_picture", lambda *_: picture(1080, 1920, (90, 110, 130)))
    producer.told("Make the end picture.", end_picture(), "Started.")
    producer.steps.run_next()
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    with_end = filmed(producer, end_picture=end.pk)
    print("ACTION WITH END PICTURE:", with_end)
    assert with_end.startswith("Started filming")
    counted = recorded(api, session_id, kind=notices.CUT_PHOTO_FILMED_PAST_EDGE.name)
    print("NOTICES:", counted)
    assert len(counted) == 1


def test_with_the_setting_off_it_is_filmed_and_the_fact_still_told(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    blocks: Any,
) -> None:
    settings.TINY_FILM_BLOCK = False
    _, answer = fitted(producer, fake_model, product_page_url)
    assert FACT in answer

    assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()


def test_an_archived_clip_replay_is_filmed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
) -> None:
    fitted(producer, fake_model, product_page_url)

    with key_moment.replay_archived_clip():
        assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()


def test_a_tiny_real_product_small_in_the_frame_gets_the_real_product_fact_not_the_tiny_line(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    blocks: Any,
) -> None:
    small = {"box": {"left": 0.48, "top": 0.4, "right": 0.5, "bottom": 0.42}}
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(1200, 1600, (9, 9, 9)))
    Product.objects.update(longest_side_mm=9)
    finder(fake_model, small)
    producer.told("Use the shop photo for the scene.", ("use_shop_photo", CROP), "Fitting.")
    if producer.steps.held:
        producer.steps.run_next()
    answer = recent_results(fake_model)[-1].text
    assert answer.count(FACT) == 1
    assert small_in_frame.HOW_TO_PIN not in answer and VIDEO_FACT not in answer

    refused = filmed(producer, move="action")
    assert refused.startswith("Refused") and FACT in refused
    assert VIDEO_FACT not in refused
    assert len(blocks()) == 1
