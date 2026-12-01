"""Edit a checked plan through the Producer and read the resulting scene cards."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from gateway.fake import FakeModel
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import ScriptedProducer, results_of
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
    return api.get(f"/api/sessions/{session_id}/scenes/").json()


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
    assert (first.on_screen, first.sound, first.kind) == ("product", "voice_over", "broll")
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
        "seconds": None,
        "starts_from": "real_photo",
        "start_photo": 90,
        "saved_person_in_shot": True,
    }

    producer.told(
        "Try opening on the shop photo.",
        ("edit_scene", {"scene": 1, "scene_plan": changes}),
        "The plan needs a correction.",
    )

    (refused,) = results_of("edit_scene")
    assert "Scene 1: Give the scene a length in seconds." in refused
    assert "Scene 1: A shot of only the product or text cannot show the saved person." in refused
    assert "Scene 1: The library has no picture 90." in refused
    assert (
        "Scene 1: Voice-over on a shot starting from a shop photo cannot be filmed yet." in refused
    )
    assert list(job.scenes.order_by("number").values()) == before


def test_changing_only_the_length_makes_the_old_clip_stale_but_keeps_its_facts(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    scene = Job.objects.get().scenes.get(number=2)
    clip = _keep_a_clip(scene)

    producer.told(
        "Give the product shot another half second.",
        ("edit_scene", {"scene": 2, "scene_plan": {**MIXED_SCENES[1], "seconds": 5.5}}),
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
