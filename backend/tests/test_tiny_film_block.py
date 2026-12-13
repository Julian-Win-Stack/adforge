"""A tiny product small in its starting picture (#1630): the picture's answer tells the Producer
the measured size, the video fact and how to pin the last frame, and a film call with no
pinned last frame is refused before anything is paid. TINY_FILM_BLOCK=0 turns the refusal off.
Through the chat, outside services faked."""

import json
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.scene_agent import small_in_frame
from chat.models import Message
from gateway.fake import FakeModel
from jobs import notices
from jobs.models import ProducedItem, Product, SceneStep
from jobs.tiny_product import VIDEO_FACT

from .conftest import ScriptedProducer, handoffs, recorded, results_of
from .test_enlarged_picture_check import checked_finds, drawing, tall
from .test_one_agent_film import film
from .test_product_guides import drawn_scene, tiny
from .test_product_guides import saved_plan as saved_plan
from .test_scene_end_pictures import end_picture

pytestmark = pytest.mark.django_db(transaction=True)
in_a_chat = pytest.mark.usefixtures("drawing")

assert tiny and drawing  # fixtures, imported for their names

SMALL, NOT_SMALL = 57, 93  # of a 2048 px picture: 2.7% (floored) and 4.54%
MOVEMENT = "The product rests where it is while the light shifts."


def picture_answer() -> str:
    """Everything the Producer was given so far, the starting picture's answer among it."""
    told = json.dumps(handoffs("produce"))
    assert "Starting picture" in told
    return told


def drawn_at(fake_model: FakeModel, producer: ScriptedProducer, pixels: int) -> ProducedItem:
    checked_finds(fake_model, tall(pixels))
    drawn_scene(producer)
    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert (picture.ruling or {}).get("product_height_px") == pixels
    return picture


def filmed(producer: ScriptedProducer, **details: Any) -> str:
    producer.told("Film it.", film(product_movement=MOVEMENT, **details), "On it.")
    return results_of("film")[-1]


def close_frame(producer: ScriptedProducer) -> int:
    producer.told("Preview a close frame.", ("show_close_frame", {"scene": 1, "closeness": 2}), "")
    return ToolCall.objects.filter(tool="show_close_frame").latest("pk").pk


@pytest.fixture
def blocks(api: APIClient, session_id: str) -> Any:
    """The film refusals recorded for the chat, as (level, text)."""
    return lambda: recorded(api, session_id, kind=notices.TINY_FILM_BLOCKED.name)


def assert_refused(answer: str, fake_model: FakeModel) -> None:
    assert answer.startswith("Refused")
    assert f"{SMALL} px" in answer and "2.7%" in answer
    assert VIDEO_FACT in answer
    # The size that passes, for this picture: 4.5% of 2048 px.
    assert "93 px" in answer
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
    assert fake_model.broll_clips_asked == []


@in_a_chat
def test_an_unpinned_clip_of_a_tiny_product_small_in_the_frame_is_refused_and_recorded(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    settings: Settings,
    blocks: Any,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_to_sentry: list[str] = []
    monkeypatch.setattr(
        "adforge.monitoring.failed", lambda name, *_, **__: sent_to_sentry.append(name)
    )
    picture = drawn_at(fake_model, producer, SMALL)
    told = picture_answer()
    assert f"{SMALL} px" in told and "2.7%" in told
    assert VIDEO_FACT in told and small_in_frame.HOW_TO_PIN in told

    assert_refused(filmed(producer, move="action"), fake_model)

    [(_, text)] = blocks()
    assert f"Chat {session_id}, scene 1:" in text
    assert f"product {SMALL} of 2048 px tall in starting picture {picture.pk}" in text
    # A record of the rule working: never sent to Sentry, never shown in the chat.
    assert notices.TINY_FILM_BLOCKED.name not in sent_to_sentry
    assert not Message.objects.filter(role=Message.Role.NOTICE, text=text).exists()


@in_a_chat
def test_a_pinned_last_frame_is_filmed(
    fake_model: FakeModel, producer: ScriptedProducer, settings: Settings, blocks: Any
) -> None:
    drawn_at(fake_model, producer, SMALL)
    producer.told("Make the end picture.", end_picture(), "Started.")
    producer.steps.run_next()
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)

    assert filmed(producer, end_picture=end.pk).startswith("Started filming")
    assert not blocks()


@in_a_chat
def test_a_push_in_to_a_close_frame_is_filmed_and_a_pull_back_is_refused(
    fake_model: FakeModel, producer: ScriptedProducer, settings: Settings, blocks: Any
) -> None:
    drawn_at(fake_model, producer, SMALL)
    frame = close_frame(producer)

    assert_refused(filmed(producer, move="pull back", close_frame=frame), fake_model)
    assert filmed(producer, move="push in", close_frame=frame).startswith("Started filming")
    assert len(blocks()) == 1


@in_a_chat
def test_a_tiny_product_just_over_the_line_is_filmed_and_not_told(
    fake_model: FakeModel, producer: ScriptedProducer, settings: Settings, blocks: Any
) -> None:
    drawn_at(fake_model, producer, NOT_SMALL)
    assert small_in_frame.HOW_TO_PIN not in picture_answer()

    assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()


@in_a_chat
def test_a_picture_with_no_measurement_is_filmed(
    fake_model: FakeModel, producer: ScriptedProducer, settings: Settings, blocks: Any
) -> None:
    checked_finds(fake_model, None)
    drawn_scene(producer)
    assert "product_height_px" not in (
        ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE).ruling or {}
    )

    assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()


@in_a_chat
def test_a_product_that_is_not_tiny_is_filmed(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    settings: Settings,
    tiny: Product,
    blocks: Any,
) -> None:
    picture = drawn_at(fake_model, producer, SMALL)
    tiny.longest_side_mm = 30
    tiny.save(update_fields=["longest_side_mm"])

    assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()
    assert (picture.ruling or {}).get("product_height_px") == SMALL


@in_a_chat
def test_with_the_setting_off_the_small_clip_is_filmed_and_the_fact_still_told(
    fake_model: FakeModel, producer: ScriptedProducer, settings: Settings, blocks: Any
) -> None:
    settings.TINY_FILM_BLOCK = False
    drawn_at(fake_model, producer, SMALL)
    told = picture_answer()
    assert f"{SMALL} px" in told and small_in_frame.HOW_TO_PIN in told

    assert filmed(producer, move="action").startswith("Started filming")
    assert not blocks()


@pytest.mark.parametrize(
    ("pixels", "full", "small"),
    [(57, 2048, True), (92, 2048, True), (93, 2048, False), (0, 2048, False), (57, 0, False)],
)
def test_small_in_the_frame_is_under_four_and_a_half_percent_of_the_height(
    pixels: int, full: int, small: bool
) -> None:
    ruling = {"product_height_px": pixels, "picture_height_px": full}
    assert (small_in_frame.measured(ruling) is not None) is small


def test_no_measurement_is_not_small() -> None:
    assert small_in_frame.measured(None) is None
    assert small_in_frame.measured({"status": "passed"}) is None


def test_a_height_just_under_the_line_never_reads_as_the_line() -> None:
    small = small_in_frame.measured({"product_height_px": 92, "picture_height_px": 2048})
    assert small is not None
    assert "4.4%" in small.told() and small.passes == 93
