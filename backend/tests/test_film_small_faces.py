"""The film form tells the Producer that the video model plays face and feeling words bigger
than they are written, so shown emotion is asked for small. Nothing checks or refuses big
acting: a request that asks for it is sent as written (spec #1484, ticket #1486)."""

import re

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn

from .conftest import ScriptedProducer, handoffs, recorded, results_of
from .test_film_product_words_shot import drawn
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

BIG_ACTING = "She hugs him tight and a big, beaming smile breaks across her face."


@pytest.fixture
def planned(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> ScriptedProducer:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    return producer


def offered_actions_box(fake_model: FakeModel) -> str:
    [spec] = [spec for spec in fake_model.turns_taken[-1].tools if spec.name == "film"]
    description = spec.arguments.model_fields["actions"].description
    assert description is not None
    return description


def test_the_film_form_tells_the_producer_the_video_model_plays_faces_bigger(
    planned: ScriptedProducer, fake_model: FakeModel
) -> None:
    drawn(planned)
    box = offered_actions_box(fake_model)

    assert "in time order" in box
    assert "video model" in box and "bigger than" in box
    assert "small" in box and "relaxed face" in box
    assert "hands" in box
    assert "owner" in box
    assert not re.search(r"\b(never|always|must)\b", box, re.IGNORECASE)


def test_a_film_request_that_asks_for_big_acting_is_sent_as_written(
    planned: ScriptedProducer, api: APIClient, session_id: str
) -> None:
    drawn(planned)
    before = recorded(api, session_id)
    planned.told("Film it.", film(actions=BIG_ACTING), "The clip is underway.")

    assert results_of("film")[-1].startswith("Started")
    planned.steps.run_next()
    [sent] = handoffs("make_broll_clip")
    assert BIG_ACTING in sent["prompt"]
    assert recorded(api, session_id) == before
