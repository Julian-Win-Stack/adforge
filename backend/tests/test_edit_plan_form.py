"""Edit a free-scene plan through the Producer and read the resulting scene cards."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from gateway.fake import FakeModel, turn
from jobs.library import SentList
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.work import scene_speech

from .conftest import ScriptedProducer, results_of
from .test_one_agent_scene_pictures import draw, recent_results
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, free_scene_from, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def filming_receipt(scene: Scene) -> dict[str, Any]:
    """A kept clip records the voice it was sent, including silence."""
    words, _, _ = scene_speech(scene)
    return SentList(
        colour="green",
        pictures=[],
        pieces=[],
        left_out=[],
        recolours=[],
        prompt="Film the planned scene.",
        voice_words=words,
    ).model_dump(mode="json")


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
        job=scene.job,
        step=step,
        kind=ProducedItem.Kind.CLIP,
        file=f"scene-{scene.number}.mp4",
        sent=filming_receipt(scene),
    )


def _cards(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = api.get(f"/api/sessions/{session_id}/scenes/").json()
    return cards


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
        ("edit_scene", {"scene": 1, "scene_plan": free_scene_from(MIXED_SCENES[1])}),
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
        ("add_scene", {"at": 2, "scene_plan": free_scene_from(product)}),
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
    changes = free_scene_from(MIXED_SCENES[1]) | {
        "seconds": 0,
        "start_photo": 90,
    }

    producer.told(
        "Try opening on the shop photo with text and a voice-over.",
        ("edit_scene", {"scene": 1, "scene_plan": changes}),
        "The plan needs a correction.",
    )

    (refused,) = results_of("edit_scene")
    assert "Choose a cut above zero and at most 15 seconds" in refused
    assert "The library has no picture 90." in refused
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
        ("edit_scene", {"scene": 2, "scene_plan": free_scene_from(product) | {"seconds": 5.5}}),
        "I changed its length.",
    )

    assert "clip is stale" in results_of("edit_scene")[-1]
    scene.refresh_from_db()
    assert scene.seconds == 5.5
    assert scene.fact_checked
    [card] = _cards(api, producer.session_id)
    assert card["scene"] == 2
    [earlier] = card["versions"]
    assert earlier["clip"] == clip.pk
    assert not earlier["in_ad"]


def test_a_running_draw_stays_with_its_scene_after_reordering(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told("Draw scene two.", draw(2), "It is underway.")
    step = SceneStep.objects.get(kind=SceneStep.Kind.DRAW_SCENE_PICTURE)
    assert step.status == SceneStep.Status.RUNNING

    producer.told(
        "Open with this scene.",
        ("reorder_scenes", {"order": [2, 1, 3]}),
        "I moved it to the opening.",
    )

    assert "Nothing made for the ad is stale" in results_of("reorder_scenes")[-1]
    assert Scene.objects.get(pk=step.scene_id).number == 1
    producer.steps.run_next()
    step.refresh_from_db()
    assert step.status == SceneStep.Status.FINISHED
    assert step.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE).scene_id == step.scene_id
    assert recent_results(fake_model)[-1].pictures
