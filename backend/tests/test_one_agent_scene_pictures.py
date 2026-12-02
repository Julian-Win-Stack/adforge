from collections.abc import Callable
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import tasks
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import StepFinished
from jobs.library import library_of
from jobs.models import Job

from .conftest import HeldSteps, WorkerStopped, checked_plan, handoffs, results_of
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

FIRST_DESCRIPTION = "The product stands on a wooden table in soft morning light."
SECOND_DESCRIPTION = "Frame the product from the side on a dark shelf."
PICTURE_FAILS = {
    **PICTURE_PASSES,
    "physics": {"passes": False, "says": "The handle floats beside the product."},
}


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.ONE_AGENT = True


def draw(scene: int = 1, **details: Any) -> tuple[str, dict[str, Any]]:
    return "draw_scene_picture", {"scene": scene, "description": FIRST_DESCRIPTION, **details}


def recent_results(fake: FakeModel) -> list[StepFinished]:
    return [
        event
        for event in fake.turns_taken[-1].handoff.conversation
        if isinstance(event, StepFinished)
    ]


@pytest.mark.parametrize("the_plan", [checked_plan(product_photos=[1])], indirect=True)
def test_the_one_agent_draws_two_scenes_and_sees_each_result_as_it_finishes(
    api: APIClient,
    session_id: str,
    planned: None,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_FAILS, PICTURE_PASSES)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                draw(picks=[{"library_item": 2, "take": "Use its angle."}]),
                draw(2, description=SECOND_DESCRIPTION),
            ]
        ),
        turn(),
    )
    say("Draw the first two scenes.")

    tools = {tool.name for tool in fake_model.turns_taken[-1].tools}
    assert "draw_scene_picture" in tools
    assert "start_scene_agent" not in tools
    assert len(steps.held) == 2
    assert all("started" in result.casefold() for result in results_of("draw_scene_picture"))
    assert not handoffs("draw_scene_picture")

    fake_model.respond("produce", turn())
    steps.run_next()
    [first] = recent_results(fake_model)
    assert len(steps.held) == 1
    assert "scene 1" in first.text.lower()
    assert '"status": "failed"' in first.text
    assert "The handle floats beside the product." in first.text
    assert "starting pictures 1 of 6" in first.text
    [picture] = first.pictures
    assert picture.label.removeprefix("Starting picture ").isdigit()
    [drawn] = handoffs("draw_scene_picture")
    originals = {item.number: item.file for item in library_of(Job.objects.get())}
    assert FIRST_DESCRIPTION in drawn["prompt"]
    assert "Use its angle." in drawn["prompt"]
    assert "Do not alter the product design." in drawn["prompt"]
    assert {originals[1], originals[2]} <= set(drawn["pictures"])

    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    assert cards[0]["pictures"][0]["url"].endswith(picture.key)

    fake_model.respond("produce", turn())
    steps.run_next()
    second = recent_results(fake_model)[-1]
    assert "scene 2" in second.text.lower()
    assert '"status": "passed"' in second.text
    assert second.pictures


def test_a_missing_reference_is_refused_before_work_starts(
    planned: None, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond(
        "produce",
        turn(
            calls=[
                draw(picks=[{"library_item": 999, "take": "Use its angle."}]),
                draw(picks=[{"picture": 999, "take": "Use its background."}]),
            ]
        ),
        turn(),
    )
    say("Use the photos for the scene.")
    library, picture = results_of("draw_scene_picture")
    assert "999" in library and "Choose existing photos" in library
    assert "999" in picture and "Use the picture number" in picture
    assert not steps.held
    assert not handoffs("draw_scene_picture")


def test_the_run_can_reuse_a_picture_and_refuses_a_seventh_draw(
    planned: None, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    picks: list[dict[str, Any]] = []
    for attempt in range(1, 7):
        fake_model.respond("produce", turn(calls=[draw(picks=picks)]))
        say(f"Please draw picture {attempt}.")
        steps.run_next()
        latest = recent_results(fake_model)[-1]
        assert f"starting pictures {attempt} of 6" in latest.text
        if not picks:
            [starting] = latest.pictures
            picks = [
                {
                    "picture": int(starting.label.removeprefix("Starting picture ")),
                    "take": "Keep the setting.",
                }
            ]
    second = handoffs("draw_scene_picture")[1]
    assert starting.key in second["pictures"]
    assert picks[0]["take"] in second["prompt"]

    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw it a seventh time.")
    assert "6" in results_of("draw_scene_picture")[-1]
    assert not steps.held
    assert len(handoffs("draw_scene_picture")) == 6


def test_restarting_a_paid_draw_recovers_the_picture_without_drawing_again(
    planned: None, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[draw()]))
    fake_model.respond("check_scene_picture", WorkerStopped(), PICTURE_PASSES)
    say("Draw the first scene.")

    with pytest.raises(WorkerStopped):
        steps.run_next()
    assert len(handoffs("draw_scene_picture")) == 1
    assert not recent_results(fake_model)

    tasks.carry_on_after_the_worker_starts()
    steps.run_held()

    assert len(handoffs("draw_scene_picture")) == 1
    [result] = recent_results(fake_model)
    assert "starting pictures 1 of 6" in result.text
    assert result.pictures


def test_pause_cancels_a_queued_draw_and_refuses_new_work(
    api: APIClient,
    session_id: str,
    planned: None,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    def pause_while_choosing() -> None:
        response = api.post(f"/api/sessions/{session_id}/pause/", {})
        assert response.status_code == 200

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond(
        "produce", turn(calls=[draw()]), meanwhile(pause_while_choosing, turn(calls=[draw(2)]))
    )
    say("Draw the scenes.")

    first, second = results_of("draw_scene_picture")
    assert "started" in first.casefold()
    assert "paused" in second.casefold()
    assert len(steps.held) == 1
    steps.run_held()
    assert not handoffs("draw_scene_picture")
