"""The film form tells the Producer to write actions and eye targets because the video model
plays face and feeling words bigger than written (#1813). A request that asks for big acting
is sent as written (#1486)."""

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


def test_the_film_form_tells_the_producer_to_write_actions_and_eye_targets(
    planned: ScriptedProducer, fake_model: FakeModel
) -> None:
    drawn(planned)
    assert offered_actions_box(fake_model) == (
        "What happens from the first frame to the last, in time order. The video model plays face "
        "and feeling words bigger than they are written: a written smile comes out as a wide grin, "
        "and 'her eyes fill' comes out as crying. So write what the person does. Their eyes stay "
        "on what their hands are doing, and go somewhere new only when the body does. What they "
        "are on is inside the frame. And leave face and feeling words out: the feeling shows "
        "through what they do. When the shop owner asks for a bigger reaction or a specific "
        "gesture, their words decide. A "
        "glint, sparkle or flash written on a gemstone comes out as a white star burst that "
        "covers the stone, while light passing softly over it keeps the stone in view, so write "
        "the light that way unless the shop owner asks for a sparkle."
    )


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
