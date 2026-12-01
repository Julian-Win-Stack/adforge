"""Edit a checked plan through the Producer and read the resulting scene cards."""

from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.scene_tools import start_pending_note
from gateway.fake import FakeModel, turn
from gateway.types import Turn
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import ScriptedProducer, facts_ok, handoffs, results_of
from .test_scene_agent_changes import change
from .test_write_plan import MIXED_SCENES, plan, write_through_chat

pytestmark = pytest.mark.django_db(transaction=True)


def _keep_a_clip(scene: Scene) -> ProducedItem:
    """Supply a clip already delivered by the filming step."""
    call = ToolCall.objects.get(tool="write_plan")
    scene.status = Scene.Status.FINISHED
    scene.fact_checked = True
    scene.save(update_fields=["status", "fact_checked"])
    step = scene.steps.create(
        tool_call=call,
        kind=SceneStep.Kind.CLIP,
        status=SceneStep.Status.FINISHED,
        **SceneStep.snapshot(scene),
    )
    return scene.produced.create(
        job=scene.job, step=step, kind=ProducedItem.Kind.CLIP, file=f"scene-{scene.number}.mp4"
    )


def _cards(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = api.get(f"/api/sessions/{session_id}/scenes/").json()
    return cards


def _have_checked_scenes() -> None:
    job = Job.objects.get()
    job.scenes.update(fact_checked=True)
    job.produced.create(kind=ProducedItem.Kind.PORTRAIT, file="presenter.png")


def _start_scene(producer: ScriptedProducer, number: int) -> SceneStep:
    producer.told(
        "Go ahead with this shot.",
        (
            "start_scene_agent",
            {"scene": number, "instruction": "Film the shot.", "quotes": ["Go ahead"]},
        ),
        "I started the scene.",
    )
    return SceneStep.objects.select_related("scene").get(kind=SceneStep.Kind.SCENE_AGENT)


def test_a_talking_scene_can_become_a_product_voice_over_without_reusing_its_clip(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    other_talking = {**MIXED_SCENES[0], "shows": "The presenter sets down the mug."}
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=[MIXED_SCENES[0], other_talking])
    )
    first = Job.objects.get().scenes.get(number=1)
    clip = _keep_a_clip(first)
    assert _cards(api, producer.session_id)[0]["versions"][0]["in_ad"]

    producer.told(
        "Open on the mug with her voice over it.",
        ("edit_scene", {"scene": 1, "scene_plan": MIXED_SCENES[1]}),
        "I'll check the new shot before making it.",
    )

    assert results_of("edit_scene")[-1].startswith("Changed the plan:")
    first.refresh_from_db()
    assert (first.on_screen, first.sound, first.kind) == (
        "product",
        "voice_over",
        Scene.Kind.SILENT,
    )
    assert first.silent is not None and first.silent["start"] == "ai scene"
    assert first.saved_person_in_shot is False
    assert not first.fact_checked
    assert first.status == Scene.Status.PLANNED
    [earlier] = _cards(api, producer.session_id)[0]["versions"]
    assert earlier["clip"] == clip.pk
    assert not earlier["in_ad"]


def test_add_remove_and_reorder_a_product_scene_without_replacing_the_kept_clips(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    other_talking = {**MIXED_SCENES[0], "shows": "The presenter sets down the mug."}
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=[MIXED_SCENES[0], other_talking])
    )
    first, last = list(Job.objects.get().scenes.order_by("number"))
    first_clip, last_clip = _keep_a_clip(first), _keep_a_clip(last)
    product = {**MIXED_SCENES[2], "on_screen": "product", "shows": "The mug fills the frame."}

    producer.told(
        "Add a silent product shot between those two.",
        ("add_scene", {"at": 2, "scene_plan": product}),
        "I added the product shot.",
    )
    assert results_of("add_scene")[-1].startswith("Changed the plan:")
    added = Job.objects.get().scenes.get(number=2)
    assert (added.kind, added.sound, added.line) == ("silent", "music", "")
    added_clip = _keep_a_clip(added)

    producer.told(
        "Open with the product shot.",
        ("reorder_scenes", {"order": [2, 1, 3]}),
        "The product shot is first.",
    )
    assert "Nothing made for the ad is stale." in results_of("reorder_scenes")[-1]
    cards = _cards(api, producer.session_id)
    assert [(each["scene"], each["versions"][0]["clip"]) for each in cards] == [
        (1, added_clip.pk),
        (2, first_clip.pk),
        (3, last_clip.pk),
    ]
    assert all(each["versions"][0]["in_ad"] for each in cards)

    producer.told(
        "Remove the middle scene.",
        ("remove_scene", {"scene": 2}),
        "I removed that scene.",
    )
    assert results_of("remove_scene")[-1].startswith("Changed the plan:")
    assert [
        (each["scene"], each["versions"][0]["clip"]) for each in _cards(api, producer.session_id)
    ] == [(1, added_clip.pk), (2, last_clip.pk)]
    assert ProducedItem.objects.filter(pk=first_clip.pk).exists()


def test_a_refused_edit_returns_all_problems_and_leaves_the_plan_unchanged(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    job = Job.objects.get()
    before = list(job.scenes.order_by("number").values())
    changes = {
        **MIXED_SCENES[1],
        "on_screen": "text",
        "seconds": None,
        "starts_from": "real_photo",
        "start_photo": 90,
        "saved_person_in_shot": True,
    }

    producer.told(
        "Try opening on the shop photo with text and a voice-over.",
        ("edit_scene", {"scene": 1, "scene_plan": changes}),
        "The plan needs a correction.",
    )

    (refused,) = results_of("edit_scene")
    assert "Scene 1: Give the scene a length in seconds." in refused
    assert "Scene 1: A shot of only the product or text cannot show the saved person." in refused
    assert "Scene 1: An only-text scene has no starting photo." in refused
    assert "Scene 1: The library has no picture 90." in refused
    assert "Scene 1: Only-text scenes cannot have a voice-over." in refused
    assert list(job.scenes.order_by("number").values()) == before


def test_changing_only_the_length_makes_the_old_clip_stale_but_keeps_its_facts(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    product = {
        **MIXED_SCENES[1],
        "line": "Gently turn the stoneware mug so you can see its glazed finish and handle.",
    }
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[MIXED_SCENES[0], product, *MIXED_SCENES[2:]]),
    )
    scene = Job.objects.get().scenes.get(number=2)
    clip = _keep_a_clip(scene)

    producer.told(
        "Give the product shot another half second.",
        ("edit_scene", {"scene": 2, "scene_plan": {**product, "seconds": 5.5}}),
        "I changed its length.",
    )

    assert "clip is stale" in results_of("edit_scene")[-1]
    scene.refresh_from_db()
    assert scene.seconds == 5.5
    assert scene.fact_checked
    [card] = _cards(api, producer.session_id)
    [earlier] = card["versions"]
    assert earlier["clip"] == clip.pk
    assert not earlier["in_ad"]


def test_the_scene_agent_can_check_new_words_for_a_shared_action_but_cannot_change_its_path(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    action = "The whole mug sits beside the window."
    talking, product = ({**each, "shows": action} for each in MIXED_SCENES[:2])
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[talking, product]))
    _have_checked_scenes()
    _start_scene(producer, 2)
    line = "The smooth glaze catches the light when morning comes through the window."
    new_action = "Two whole mugs sit beside the window."
    finding = "Scene 1 shows one mug."
    fake_model.respond("fact_check", facts_ok(2), facts_ok(2))
    fake_model.respond("check_scene_cohesion", {"decision": "mismatch", "reason": finding})

    def finish() -> Turn:
        scene = Scene.objects.get(number=2)
        assert (scene.shows, scene.person_shown) == (new_action, Scene.PersonShown.NO_FACE)
        return turn(
            calls=[("give_up", {"reason": "A new shot still needs the Producer's go-ahead."})]
        )

    fake_model.respond(
        "scene_agent",
        turn(calls=[change(line=line, shows=action, kind="talking", person_shown="has face")]),
        turn(
            calls=[
                change(
                    line=line,
                    shows=action,
                    kind_why="The close view lets us see the glaze.",
                    person_shown="has face",
                )
            ]
        ),
        turn(calls=[change(line=line, shows=new_action, person_shown="has face")]),
        finish,
    )

    producer.steps_run()

    refused, accepted, changed_action = results_of("change_scene")
    assert "change this scene's filming path in the plan" in refused
    assert "The scene row changed: line." in accepted
    assert "product" in accepted and "voice over" in accepted and "saved person: no" in accepted
    assert f"Cohesion check: {finding}" in changed_action
    assert f"Shows: {new_action}" in changed_action and "saved person: no" in changed_action
    assert handoffs("fact_check")[-1]["lines"][0]["line"] == line


def test_a_pending_note_reopens_the_same_scene_after_it_moves(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    _have_checked_scenes()
    step = _start_scene(producer, 2)

    producer.told(
        "Keep the mug in the light and open with this scene.",
        (
            "pass_note",
            {
                "scenes": [
                    {
                        "scene": 2,
                        "instruction": "Keep the mug in the light.",
                        "quotes": ["Keep the mug in the light"],
                    }
                ]
            },
        ),
        ("reorder_scenes", {"order": [2, 1, 3]}),
        "I moved the scene and passed on the note.",
    )
    assert "Nothing made for the ad is stale" in results_of("reorder_scenes")[-1]

    # The worker loaded the step before the reorder. Its finished clip commits before
    # it can reopen the note, which arrived just as that work was ending.
    step.status = SceneStep.Status.FINISHED
    step.finished_at = timezone.now()
    step.save(update_fields=["status", "finished_at"])
    fixing = step.agent_fix
    fixing.finished_at = fixing.scene_runs.get(number=1).created_at
    fixing.save(update_fields=["finished_at"])
    assert step.scene.number == 2
    assert Scene.objects.get(pk=step.scene_id).number == 1

    assert start_pending_note(step)

    follow_up = ToolCall.objects.get(tool="pass_note").scene_steps.get()
    assert (follow_up.scene_id, follow_up.scene.number) == (step.scene_id, 1)
