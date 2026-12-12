"""Both picture checks pass every reported fault back to the Producer."""

import json
from typing import Any

import pytest

from gateway.fake import FakeModel
from gateway.types import StepFinished
from jobs.models import ProducedItem, Scene

from .conftest import ScriptedProducer
from .test_clip_judge import product
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import recent_results
from .test_page_views_to_the_judge import page_draw, page_views_plan  # noqa: F401
from .test_scene_pictures import END_PICTURE_PASSES, PICTURE_PASSES

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("page_views_plan")]

TWO_FAULTS = {
    "passes": False,
    "says": "The logo on the front is faded. The back panel has three extra dots in its "
    "top corner.",
}
END_FRAME = (
    "make_end_picture",
    {
        "scene": 2,
        "keep": ["the mug and the table"],
        "change": "Fill the mug with tea.",
    },
)


def still_flagged(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """The check's answer, given again to the check after code redraws a flagged product
    (agents/scene_agent/product_redraw.py), so the flag reaches the Producer."""
    return [answer, answer] if answer["product_same"]["passes"] is False else [answer]


def make_both_pictures(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    starting_answer: dict[str, Any],
    end_answer: dict[str, Any],
) -> tuple[StepFinished, StepFinished]:
    """Film the first picture, then make an end picture to address the clip finding."""
    fake_model.respond(
        "check_scene_picture", *still_flagged(starting_answer), *still_flagged(end_answer)
    )
    fake_model.respond("check_clip_product", product("fail", "The mug stays empty."))
    producer.told("Draw the starting picture.", page_draw())
    producer.steps.run_held()
    starting = recent_results(fake_model)[-1]

    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=2).line})
    producer.told("Film the scene.", film(2))
    producer.steps.run_held()
    assert "The mug stays empty." in recent_results(fake_model)[-1].text

    producer.told("Make an end frame where the mug is full.", END_FRAME)
    producer.steps.run_held()
    return starting, recent_results(fake_model)[-1]


def test_both_picture_checks_ask_for_every_wrong_part(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    make_both_pictures(fake_model, producer, PICTURE_PASSES, END_PICTURE_PASSES)

    asked = [request for request in fake_model.asked if request.purpose == "check_scene_picture"]
    assert len(asked) == 2
    for request, expected in zip(asked, (PICTURE_PASSES, END_PICTURE_PASSES), strict=True):
        schema = request.output.model_json_schema()
        assert set(schema["properties"]) == set(expected)
        answer = schema["$defs"]["Answer"]
        says = answer["properties"]["says"]["description"]
        assert "every wrong part" in says
        assert "each with where it is" in says
        assert "passes" in says and "short" in says


def test_two_faults_reach_the_producer_unchanged(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    start, end = make_both_pictures(
        fake_model,
        producer,
        {**PICTURE_PASSES, "product_same": TWO_FAULTS},
        {**END_PICTURE_PASSES, "product_same": TWO_FAULTS},
    )

    assert json.dumps(TWO_FAULTS) in start.text
    assert json.dumps(TWO_FAULTS) in end.text
    stored = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    assert stored.ruling == {
        "status": "failed",
        "answers": {**END_PICTURE_PASSES, "product_same": TWO_FAULTS},
    }


@pytest.mark.parametrize("failing", [None, "product_same", "physics", "product_ready"])
def test_the_verdict_is_unchanged(
    fake_model: FakeModel, producer: ScriptedProducer, failing: str | None
) -> None:
    answers = dict(PICTURE_PASSES)
    if failing == "product_ready":
        answers[failing] = {"passes": False, "says": "The cap is still on in the first frame."}
    elif failing:
        answers[failing] = TWO_FAULTS
    fake_model.respond("check_scene_picture", *still_flagged(answers))
    producer.told("Draw the starting picture.", page_draw())
    producer.steps.run_held()

    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=2)
    assert made.ruling is not None
    assert made.ruling["status"] == ("failed" if failing else "passed")
    if failing:
        assert str(answers[failing]["says"]) in recent_results(fake_model)[-1].text
