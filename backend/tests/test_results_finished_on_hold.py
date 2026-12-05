"""A picture that finished while the work was on hold (spec #1183, ticket #1189) is shown in
the chat when the producer resumes the work unchanged, once, before any notice of new work;
when the scene's plan or the ad's chosen plan changed since the step started, it is never
shown, and stays saved. Driven through the chat, outside services faked."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.resume_tool import KEPT_ON_HOLD, SHOWN_ON_HOLD
from gateway.fake import FakeModel, turn
from jobs import notices
from jobs.models import Job, ProducedItem, SceneStep

from .archived_cards import edit_scene_fields
from .conftest import HeldSteps, recorded, results_of
from .test_pause import (
    paused_while_scene_1_draws,
    resume,
    scene_call,
    step_of,
    three_scenes_started,
)

pytestmark = [pytest.mark.django_db(transaction=True)]

__all__ = ["three_scenes_started"]


def agent_messages(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    return [
        message
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        if message["role"] != "user"
    ]


def scene_1_pictures_shown(api: APIClient, session_id: str) -> list[int]:
    """Where in the chat scene 1's starting picture was shown."""
    return [
        index
        for index, message in enumerate(agent_messages(api, session_id))
        if any(each.get("scene") == 1 for each in message["attachments"])
    ]


@pytest.fixture
def scene_1_finished_on_hold(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner pressed Pause while scene 1's picture was being drawn; it finished on hold."""
    paused_while_scene_1_draws(api, session_id, fake_model, steps, monkeypatch)
    assert step_of(1).status == "finished"
    assert ProducedItem.objects.filter(step=step_of(1), kind="starting_picture").exists()


def test_a_picture_finished_on_hold_is_shown_once_when_the_work_carries_on_unchanged(
    api: APIClient,
    fake_model: FakeModel,
    scene_1_finished_on_hold: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    # Not before resume: the owner's word alone shows nothing.
    fake_model.respond("produce", turn(says="Shall I carry on?"))
    say("What is finished?")
    assert scene_1_pictures_shown(api, session_id) == []

    fake_model.respond(
        "produce",
        turn(
            calls=[
                resume("continue with your work"),
                scene_call(2, "Scene 2 shows the mug in use."),
            ]
        ),
        turn(says="Carrying on."),
    )
    say("continue with your work")

    [shown] = scene_1_pictures_shown(api, session_id)
    said = [message["text"] for message in agent_messages(api, session_id)]
    # Before the notice of the new work the same turn started.
    started = max(i for i, text in enumerate(said) if text == "Making scene 2's starting picture.")
    assert shown < started
    [resumed] = results_of("resume")
    assert SHOWN_ON_HOLD in resumed
    assert "scene 1's starting picture" in resumed

    # Looked at once: a later Pause and resume never shows it again.
    api.post(f"/api/sessions/{session_id}/pause/", {}, format="json")
    fake_model.respond(
        "produce", turn(calls=[resume("go on again")]), turn(says="Carrying on again.")
    )
    say("go on again")
    assert len(scene_1_pictures_shown(api, session_id)) == 1


@pytest.mark.parametrize("change", ["scene_plan", "chosen_plan"])
def test_a_picture_finished_on_hold_is_never_shown_when_the_plan_changed(
    api: APIClient,
    fake_model: FakeModel,
    scene_1_finished_on_hold: None,
    session_id: str,
    say: Callable[..., None],
    change: str,
) -> None:
    if change == "scene_plan":
        scene = step_of(1).scene
        edited = edit_scene_fields(scene, shows="A hand lifts the mug from a wooden shelf.")
        fake_model.respond(
            "produce",
            turn(calls=[("edit_scene", {"scene": 1, "scene_plan": edited, "owner_asked": True})]),
            turn(says="Scene 1 now starts on the shelf. Shall I carry on?"),
        )
        say("Make scene 1 start on a shelf")
        assert results_of("edit_scene")[-1].startswith("Changed the plan")
    else:
        # The owner picked another idea for the ad while the work was on hold.
        ad = step_of(1).scene.job
        Job.objects.filter(pk=ad.pk).update(
            chosen_plan={**(ad.chosen_plan or {}), "idea": "Another idea"}
        )

    fake_model.respond("produce", turn(calls=[resume("yes, carry on")]), turn(says="Carrying on."))
    say("yes, carry on")

    assert scene_1_pictures_shown(api, session_id) == []
    [resumed] = results_of("resume")
    assert KEPT_ON_HOLD in resumed
    assert "scene 1's starting picture" in resumed
    # Still saved, and reusable.
    assert ProducedItem.objects.filter(step=step_of(1), kind="starting_picture").exists()
    assert SceneStep.objects.get(pk=step_of(1).pk).status == "finished"
    assert recorded(api, session_id, kind=notices.HELD_RESULT_KEPT.name)
