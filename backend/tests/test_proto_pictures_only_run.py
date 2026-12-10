"""Prototype #1551 free run (try-it step 3): a pictures-only test with STOP_BEFORE_FILMING.

Throwaway; lives only on the prototype branch. The chat draws product shots, then the
Producer's film calls are answered by the switch: no clip step, nothing paid.
"""

from typing import Any

import pytest
from pytest_django import Settings

from agents.one_agent_filming import STOPPED_BEFORE_FILMING
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs.models import ProducedItem, SceneStep

from .conftest import ScriptedProducer, handoffs, results_of
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_one_agent_scene_pictures import saved_plan  # noqa: F401 (a fixture)
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def shots() -> tuple[str, dict[str, Any]]:
    return "draw_product_shots", {
        "people_place_light": "No people. A pale wooden windowsill in soft morning light.",
        "shots": [
            {
                "scene": number,
                "description": f"Shot {number}: the product alone on the sill, close.",
                "real_size": "about the size of a hand",
                "product_words": "none in view",
            }
            for number in (1, 2)
        ],
    }


@pytest.mark.parametrize("switch", [True, False])
def test_pictures_only_run(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    switch: bool,
) -> None:
    settings.STOP_BEFORE_FILMING = switch
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told("Draw the product shots.", shots(), "The pictures are underway.")
    producer.steps.run_held()
    pictures = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
    for request in handoffs("draw_product_shot"):
        print("\nSHOT PROMPT >>>", request["prompt"][-600:])
    print("PICTURES", list(pictures.values_list("scene__number", "file")))

    paid_before = ModelCall.objects.count()
    producer.told("Film both scenes.", [film(), film(2)], "Done.")
    answers = results_of("film")
    print("FILM ANSWERS", answers)
    if switch:
        assert answers == [STOPPED_BEFORE_FILMING, STOPPED_BEFORE_FILMING]
        assert not producer.steps.held
        assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
        assert not handoffs("make_broll_clip")
        new = ModelCall.objects.order_by("pk")[paid_before:]
        print("CALLS AFTER FILM", [call.purpose for call in new])
        assert {call.purpose for call in new} <= {"produce"}
    else:
        assert all(answer.startswith("Started") for answer in answers)
        assert SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).count() == 2


@pytest.mark.usefixtures("saved_plan")
def test_whole_path_look_step_then_pictures_then_switch(
    api: Any,
    session_id: str,
    fake_model: FakeModel,
    say: Any,
    steps: Any,
    settings: Settings,
) -> None:
    """Part A's free run (look line tested, rewritten once, product shots drawn with it), then
    the Producer's film calls answered by the switch."""
    from .test_prototype_look_line_free_run import (
        test_the_look_line_is_tested_rewritten_once_and_reaches_a_product_shot as part_a,
    )

    settings.STOP_BEFORE_FILMING = True
    part_a(api, session_id, fake_model, say, steps)
    before = ModelCall.objects.count()
    fake_model.respond("produce", turn(calls=[film(), film(2)]), turn(says="Pictures are ready."))
    say("Film both scenes.")
    steps.run_held()
    answers = results_of("film")
    print("\n=== FILM ANSWERS", answers)
    assert answers == [STOPPED_BEFORE_FILMING, STOPPED_BEFORE_FILMING]
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
    assert not handoffs("make_broll_clip")
    new = ModelCall.objects.order_by("pk")[before:]
    print("=== CALLS AFTER FILM", [call.purpose for call in new])
    assert {call.purpose for call in new} <= {"produce"}
