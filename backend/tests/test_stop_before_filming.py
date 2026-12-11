"""STOP_BEFORE_FILMING (issue #1593): a pictures-only test. With the switch on, the
Producer's film tool pays for no clip and tells it the pictures are the result; with it
off, filming is as it always was."""

import pytest
from pytest_django import Settings

from agents.models import SystemNote
from agents.one_agent_filming import STOPPED_BEFORE_FILMING
from gateway.fake import FakeModel, turn
from jobs.models import ProducedItem, SceneStep

from .conftest import ScriptedProducer, results_of
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

READY = "The pictures for every scene are ready."


def draw_both_pictures(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the starting pictures.", [draw(), draw(2)], "The pictures are underway.")
    producer.steps.run_held()
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count() == 2


def test_with_the_switch_on_the_film_tool_pays_for_nothing_and_the_pictures_are_the_result(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    settings.STOP_BEFORE_FILMING = True
    draw_both_pictures(producer, fake_model, product_page_url)
    settings.PRODUCER_MOST_NUDGES = 2

    producer.told("Film both scenes.", [film(), film(2)], READY)

    assert results_of("film") == [STOPPED_BEFORE_FILMING, STOPPED_BEFORE_FILMING]
    assert fake_model.broll_clips_asked == []
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
    assert not producer.steps.held
    assert producer.said()[-1] == READY
    # Scenes with pictures and no clip are finished: the Producer isn't told to carry on.
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()


def test_with_the_switch_off_the_film_tool_films_as_before(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    settings.STOP_BEFORE_FILMING = False
    draw_both_pictures(producer, fake_model, product_page_url)

    producer.told("Film both scenes.", [film(), film(2)], "Both clips are underway.")

    assert all(answer.startswith("Started") for answer in results_of("film"))
    assert SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).count() == 2
    producer.steps.run_held()
    assert len(fake_model.broll_clips_asked) == 2
