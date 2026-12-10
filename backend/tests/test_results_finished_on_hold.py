"""A picture that finished while the work was on hold (spec #1183, ticket #1189) is shown in
the chat when the producer resumes the work unchanged, once, before any notice of new work;
when the scene's plan or the ad's chosen plan changed since the step started, it is never
shown, and stays saved. Driven through the chat, outside services faked."""

from collections.abc import Callable
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import PLAN_DETAIL
from agents.resume_tool import KEPT_ON_HOLD, SHOWN_ON_HOLD
from chat import messages
from chat.models import Attachment, Session
from gateway.fake import FakeModel, turn
from jobs import notices
from jobs.models import Job, ProducedItem, SceneStep

from .archived_cards import edit_scene_fields
from .conftest import HeldSteps, ScriptedProducer, recorded, results_of
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw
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
    # Its result was saved before it was posted, so resume says its chat picture number.
    posted = Attachment.objects.filter(message__role="agent", scene=1).get()
    number = next(
        number
        for number, picture in messages.chat_pictures(posted.message.session).items()
        if picture.pk == posted.pk
    )
    assert f"scene 1's starting picture (chat picture {number})" in resumed

    # Looked at once: a later Pause and resume never shows it again.
    api.post(f"/api/sessions/{session_id}/pause/", {}, format="json")
    fake_model.respond(
        "produce", turn(calls=[resume("go on again")]), turn(says="Carrying on again.")
    )
    say("go on again")
    assert len(scene_1_pictures_shown(api, session_id)) == 1


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("scene_plan", "the scene's plan or the ad's chosen plan changed"),
        ("chosen_plan", "the scene's plan or the ad's chosen plan changed"),
        ("scene_removed", "its scene was removed from the plan"),
        ("started_before_prints", "code can't tell whether the plan changed"),
    ],
)
def test_a_picture_finished_on_hold_is_never_shown_when_the_plan_changed(
    api: APIClient,
    fake_model: FakeModel,
    scene_1_finished_on_hold: None,
    session_id: str,
    say: Callable[..., None],
    change: str,
    why: str,
) -> None:
    held = step_of(1)
    if change == "scene_plan":
        edited = edit_scene_fields(held.scene, shows="A hand lifts the mug from a wooden shelf.")
        fake_model.respond(
            "produce",
            turn(calls=[("edit_scene", {"scene": 1, "scene_plan": edited, "owner_asked": True})]),
            turn(says="Scene 1 now starts on the shelf. Shall I carry on?"),
        )
        say("Make scene 1 start on a shelf")
        assert results_of("edit_scene")[-1].startswith("Changed the plan")
    elif change == "scene_removed":
        fake_model.respond(
            "produce",
            turn(calls=[("remove_scene", {"scene": 1, "owner_asked": True, "why": "Asked."})]),
            turn(says="Scene 1 is gone. Shall I carry on?"),
        )
        say("Drop scene 1")
        assert not results_of("remove_scene")[-1].startswith("Refused")
    elif change == "chosen_plan":
        # The owner picked another idea for the ad while the work was on hold.
        ad = held.scene.job
        Job.objects.filter(pk=ad.pk).update(
            chosen_plan={**(ad.chosen_plan or {}), "idea": "Another idea"}
        )
    else:
        # A step started before plans were fingerprinted: code can't tell.
        SceneStep.objects.filter(pk=held.pk).update(plan_at_start="")

    fake_model.respond("produce", turn(calls=[resume("yes, carry on")]), turn(says="Carrying on."))
    say("yes, carry on")

    assert scene_1_pictures_shown(api, session_id) == []
    [resumed] = results_of("resume")
    assert KEPT_ON_HOLD in resumed
    assert "scene 1's starting picture" in resumed
    # Still saved, and reusable.
    assert ProducedItem.objects.filter(step=held, kind="starting_picture").exists()
    assert SceneStep.objects.get(pk=held.pk).status == "finished"
    [(_, kept)] = recorded(api, session_id, kind=notices.HELD_RESULT_KEPT.name)
    assert why in kept


def test_a_picture_finished_on_hold_is_shown_after_another_scene_got_words(
    api: APIClient,
    fake_model: FakeModel,
    scene_1_finished_on_hold: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    held = step_of(1)
    assert (held.scene.job.chosen_plan or {}).get(PLAN_DETAIL, {}).get("scenes")
    fake_model.respond(
        "produce",
        turn(calls=[("edit_scene", {"scene": 2, "overlay": "Made for slow mornings"})]),
        turn(says="Scene 2 has its words. Shall I carry on?"),
    )
    say("Put words on scene 2")
    assert results_of("edit_scene")[-1].startswith("Changed the plan")

    fake_model.respond("produce", turn(calls=[resume("yes, carry on")]), turn(says="Carrying on."))
    say("yes, carry on")

    assert len(scene_1_pictures_shown(api, session_id)) == 1
    assert SHOWN_ON_HOLD in results_of("resume")[-1]


def clips_made_on_the_card(api: APIClient, session_id: str) -> int:
    """How many times the chat told scene 1's card its clip was made."""
    return sum(
        1
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        if message["step"] == {"scene": 1, "kind": "clip", "state": "made", "ad": 1}
    )


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_clip_finished_on_hold_reaches_its_card_only_when_the_work_carries_on(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the opening.", draw(), "The picture is underway.")
    producer.steps.run_next()
    producer.told("Film the opening.", film(), "The clip is underway.")

    # The work goes on hold while the clip is being made (a Pause pressed mid-request, which
    # tests/test_pause.py drives; here the hold alone stands for it), and the clip finishes.
    Session.objects.filter(pk=session_id).update(on_hold_since=timezone.now())
    producer.steps.run_next()
    film_step = SceneStep.objects.get(kind="film_scene")
    assert film_step.status == "finished"
    assert clips_made_on_the_card(api, session_id) == 0

    producer.told("carry on", resume("carry on"), "Carrying on.")
    assert clips_made_on_the_card(api, session_id) == 1
    assert SHOWN_ON_HOLD in results_of("resume")[-1]
