"""The Producer can handle a failed run without code changing the ad's plan."""

from collections.abc import Callable

import pytest
from pytest_django import Settings as SettingsWrapper
from rest_framework.test import APIClient

from agents.models import SystemNote
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed, Turn
from jobs.models import Job, Scene, SceneAgentRun, SceneStep

from .conftest import HeldSteps, facts_ok, handoffs, recorded, results_of
from .scene_script import make_scene_clip
from .test_producer_broll import calling, checked  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_agent_changes import ACTION, change

pytestmark = pytest.mark.django_db(transaction=True)
RAW_REASON = "Please send real product-use footage so I can film this accurately."


def test_failed_scene_stays_in_the_plan_and_blocks_assembly(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    for number in (1, 3):
        make_scene_clip(fake_model, steps, say, scene=number)
    calling(fake_model, say, ("create_music", {"mood": "light upbeat"}))
    planned = Scene.objects.get(number=2)
    cards_url = f"/api/sessions/{session_id}/scenes/"
    original = api.get(cards_url).json()
    fake_model.answer_unscripted(
        "scene_agent", lambda _: turn(calls=[("give_up", {"reason": RAW_REASON})])
    )
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "start_scene_agent",
                    {"scene": 2, "instruction": "Film the planned use.", "quotes": ["Go on"]},
                )
            ]
        ),
        turn(says="Making the planned scene."),
        turn(
            calls=[
                (
                    "pass_note",
                    {
                        "scenes": [
                            {
                                "scene": 2,
                                "instruction": "Film the same action from a simpler angle.",
                                "quotes": ["Go on"],
                                "owner_asked": False,
                            }
                        ]
                    },
                )
            ]
        ),
        turn(says="I am trying a simpler angle."),
        turn(calls=[("assemble_ad", {})]),
        turn(says="I couldn't film scene 2 as planned."),
    )
    say("Go on")
    steps.run_held()

    cards = api.get(cards_url).json()
    assert [card["scene"] for card in cards] == [card["scene"] for card in original]
    scene = Scene.objects.get(number=2)
    assert (scene.pk, scene.kind, scene.line, scene.shows) == (
        planned.pk,
        planned.kind,
        planned.line,
        planned.shows,
    )
    assert SceneAgentRun.objects.filter(agent_fix__step__scene=scene).count() == 2
    assert RAW_REASON in str(handoffs("produce")[-1])
    assert any("Scene 2" in text and RAW_REASON in text for _, text in recorded(api, session_id))
    (refusal,) = results_of("assemble_ad")
    assert "scene 2 isn't finished" in refusal
    assert "film it again" in refusal.lower() and "remove it" in refusal
    assert not Job.objects.get().produced.filter(kind="finished_ad").exists()


@pytest.mark.parametrize("has_clip", [False, True], ids=["planned", "previously-filmed"])
def test_an_interrupted_scene_edit_restores_the_plan_and_keeps_the_owners_overlay(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    has_clip: bool,
) -> None:
    if has_clip:
        make_scene_clip(fake_model, steps, say, scene=2)
    planned = Scene.objects.get(number=2)
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the use.", "quotes": ["Go on"]}),
    )

    def fail_after_change() -> Turn:
        assert Scene.objects.get(pk=planned.pk).shows == ACTION
        calling(fake_model, say, ("edit_scene", {"scene": 2, "overlay": "Dishwasher safe"}))
        fake_model.respond("produce", turn(says="The scene agent was interrupted."))
        raise ClipFailed("The video service stopped.")

    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond(
        "scene_agent", turn(calls=[change()]), turn(calls=[change()]), fail_after_change
    )
    steps.run_next()

    assert not results_of("edit_scene")[-1].startswith("Refused")
    scene = Scene.objects.get(pk=planned.pk)
    assert scene.shows == planned.shows
    assert scene.overlay == "Dishwasher safe"
    assert scene.status == planned.status
    assert "The video service stopped" in str(handoffs("produce")[-1])


def test_assembly_reports_the_failed_scene_and_the_scene_still_filming(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    make_scene_clip(fake_model, steps, say, scene=1)
    calling(
        fake_model,
        say,
        *[
            (
                "start_scene_agent",
                {"scene": number, "instruction": "Film the plan.", "quotes": ["Go on"]},
            )
            for number in (2, 3)
        ],
    )
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": RAW_REASON})]))
    steps.run_next()
    calling(fake_model, say, ("assemble_ad", {}))

    (refusal,) = results_of("assemble_ad")
    assert "scene 2 isn't finished" in refusal and "remove it" in refusal
    assert "scene 3's clip is still being made" in refusal


def test_the_producer_can_wait_for_the_owner_after_explaining_a_failed_scene(
    settings: SettingsWrapper,
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    for number in (1, 3):
        make_scene_clip(fake_model, steps, say, scene=number)
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Film the plan.", "quotes": ["Go on"]}),
    )
    settings.PRODUCER_MOST_NUDGES = 2
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": RAW_REASON})]))
    fake_model.respond("produce", turn(says="Scene 2 couldn't be filmed. Remake it or remove it?"))
    steps.run_next()
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()

    # Old code added this instruction to the Producer's background results. Keep its record.
    step = SceneStep.objects.get(scene__number=2, kind=SceneStep.Kind.SCENE_AGENT)
    directive = (
        " Give this scene one different idea through pass_note, owner_asked false; "
        "after its one extra run, finish with the clip or the automatic talking recovery."
    )
    step.result = f"Background step finished: scene 2's agent gave up: {RAW_REASON}{directive}"
    step.save(update_fields=["result"])
    settings.PRODUCER_MOST_NUDGES = 0
    fake_model.respond("produce", turn(says="We can decide what works for the ad."))
    say("What happened to scene 2?")
    reread = str(handoffs("produce")[-1]["conversation"])
    assert RAW_REASON in reread
    assert "automatic talking recovery" not in reread
    assert directive in SceneStep.objects.get(pk=step.pk).result
