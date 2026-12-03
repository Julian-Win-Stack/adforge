"""The Producer reads results and owner messages while independent scenes are drawing."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from gateway.fake import FakeModel, meanwhile, turn
from jobs.models import SceneStep

from .conftest import HeldSteps, producer_turns
from .test_one_agent_scene_pictures import draw, recent_results
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, free_plan_from, plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture
def the_plan() -> dict[str, Any]:
    return free_plan_from(
        plan(scenes=[dict(MIXED_SCENES[2], start_photo=None)] * 2, person=None, voice=None)
    )


@pytest.fixture
def two_scenes_running(
    fake_model: FakeModel, planned: None, say: Callable[..., None], steps: HeldSteps
) -> int:
    fake_model.respond(
        "produce", turn(calls=[draw(), draw(2)]), turn(says="Both drawings started.")
    )
    say("Draw both scenes.")
    assert len(steps.held) == 2
    assert (
        SceneStep.objects.filter(kind=SceneStep.Kind.DRAW_SCENE_PICTURE, status="running").count()
        == 2
    )
    return producer_turns()


def test_a_draw_finishing_during_an_owner_reply_is_read_before_the_other_draw_finishes(
    fake_model: FakeModel, two_scenes_running: int, steps: HeldSteps, say: Callable[..., None]
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES, PICTURE_PASSES)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", meanwhile(steps.run_next, turn(says="It is on its way.")))
    say("How is it going?")
    assert producer_turns() > two_scenes_running
    assert len(steps.held) == 1
    assert "Scene 1" in recent_results(fake_model)[-1].text
    steps.run_held()
    assert "Scene 2" in recent_results(fake_model)[-1].text


def test_a_failed_draw_wakes_the_producer_while_the_other_draw_is_running(
    fake_model: FakeModel, two_scenes_running: int, steps: HeldSteps
) -> None:
    fake_model.respond(
        "draw_scene_picture", *[OutsideServiceDown("Drawing service unavailable.")] * 3
    )
    fake_model.respond("produce", turn(says="I'll try another way to make this shot."))
    steps.run_next()

    failed, running = SceneStep.objects.filter(kind=SceneStep.Kind.DRAW_SCENE_PICTURE).order_by(
        "scene__number"
    )
    assert failed.status == SceneStep.Status.FAILED
    assert running.status == SceneStep.Status.RUNNING
    assert producer_turns() == two_scenes_running + 1
    assert recent_results(fake_model)[-1].text.startswith("Background step failed")


def test_an_owner_message_is_read_on_the_producers_first_call_while_scenes_work(
    api: APIClient,
    fake_model: FakeModel,
    two_scenes_running: int,
    session_id: str,
    say: Callable[..., None],
) -> None:
    seen: list[tuple[str | None, str]] = []

    def poll_while_the_producer_answers() -> None:
        response = api.get(f"/api/sessions/{session_id}/messages/")
        latest = response.json()[-1]
        seen.append((response.headers.get("X-Producer-Read-Up-To"), str(latest["seq"])))

    fake_model.respond(
        "produce", meanwhile(poll_while_the_producer_answers, turn(says="The scenes are drawing."))
    )
    say("How is it going?")

    assert len(seen) == 1
    assert seen[0][0] == seen[0][1]
    assert producer_turns() == two_scenes_running + 1
    assert (
        SceneStep.objects.filter(kind=SceneStep.Kind.DRAW_SCENE_PICTURE, status="running").count()
        == 2
    )
