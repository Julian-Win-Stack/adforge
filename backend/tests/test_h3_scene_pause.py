"""Pausing an archived speaking scene leaves new work for the following owner message."""

from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from jobs.models import SceneStep

from .conftest import HeldSteps, handoffs, paid_for, results_of
from .test_one_agent_scene_pictures import draw
from .test_pause import pause
from .test_producer_broll import calling, run
from .test_scene_pictures import picture_checked  # noqa: F401
from .test_scene_talking_agent import talking_ready  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_an_owner_can_pause_a_queued_draw_and_continue_with_new_words(
    talking_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    first = "Show the mug beside the presenter."
    calling(fake_model, say, draw(1, description=first))
    [queued] = steps.held

    fake_model.respond("produce", turn(calls=[draw(1)]), turn(says="Paused."))
    assert pause(api, session_id) == {"paused": True}
    steps.run_held()
    assert SceneStep.objects.get(pk=queued).status == SceneStep.Status.CANCELLED
    assert results_of("draw_scene_picture")[-1].startswith("Refused: paused")
    assert "draw_scene_picture" not in paid_for()

    current = "Keep its handle visible beside the presenter's face."
    fake_model.respond("produce", turn(calls=[draw(1, description=current)]), turn())
    say("Continue showing the handle")
    run(fake_model, steps)

    [drawing] = handoffs("draw_scene_picture")
    assert current in drawing["prompt"]
    assert "Continue showing the handle" in str(handoffs("produce")[-1])
    assert paid_for().count("draw_scene_picture") == 1
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False
