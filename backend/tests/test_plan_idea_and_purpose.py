"""The one-agent plan records the idea and the reason for every scene."""

from typing import Any

import pytest
from django.utils import timezone

from gateway.fake import FakeModel
from jobs.models import Job, SceneStep

from .conftest import READABLE, ScriptedProducer, handoffs, results_of, told_text
from .test_write_plan import (
    MIXED_SCENES,
    free_plan_from,
    free_scene_from,
    plan,
    with_plan_detail,
    write_through_chat,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

IDEA = "  A quiet household moment turns into an invitation to slow down.  "
PURPOSES = (
    "  Make the viewer recognise the start of their own morning.  ",
    "Show how the light reveals the finish.",
    "Show what the product feels like to hold.",
)
FREE_SCENES = [free_scene_from(scene) for scene in MIXED_SCENES]


def a_plan() -> dict[str, Any]:
    return free_plan_from(
        plan(
            idea=IDEA,
            key_moment=1,
            scenes=[
                dict(scene, purpose=purpose)
                for scene, purpose in zip(FREE_SCENES, PURPOSES, strict=True)
            ],
        )
    )


def test_the_plan_requires_an_idea_and_fills_missing_or_blank_purposes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.respond("check_page", READABLE)
    incomplete = a_plan()
    del incomplete["idea"]
    without_purpose = a_plan()
    del without_purpose["scenes"][1]["purpose"]
    blank_idea = a_plan() | {"idea": "   "}
    blank_purpose = a_plan()
    blank_purpose["scenes"][1]["purpose"] = "   "
    producer.told(
        f"Plan an ad for {product_page_url}.",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", incomplete),
        ("write_plan", blank_idea),
        ("read_ad", {"scene": None}),
        ("write_plan", without_purpose),
        ("read_ad", {"scene": 2}),
        ("write_plan", blank_purpose),
        ("read_ad", {"scene": 2}),
        ("write_plan", a_plan()),
        ("read_ad", {"scene": None}),
        "The plan is ready.",
    )

    invalid, blank, omitted_purpose, empty_purpose, complete = results_of("write_plan")
    assert invalid.startswith("Refused:") and "idea" in invalid
    assert blank.startswith("Refused:") and "idea box" in blank
    for saved in (omitted_purpose, empty_purpose):
        assert saved.startswith("Saved 3 scenes")
        assert "Code changed: Scene 2 had no purpose, so its shows words are used." in saved
    assert complete.startswith("Saved 3 scenes")
    before, filled, filled_again, read = results_of("read_ad")
    assert before.startswith("Refused:")
    for scene in (filled, filled_again):
        assert f"Purpose: {FREE_SCENES[1]['shows']}" in scene
    snapshot = told_text(handoffs("produce")[-1])
    for words in (IDEA, *PURPOSES):
        assert words in read
        assert words in snapshot


def test_editing_keeps_a_purpose_until_replaced_and_adding_fills_a_missing_purpose(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, a_plan())
    new_scene = {
        **FREE_SCENES[2],
        "shows": "Hands set the mug on a folded cloth.",
        "distance": "detail",
    }
    del new_scene["purpose"]
    new_purpose = "Let the viewer see the scale against a familiar object."
    changed_showing = "The presenter leans towards the light."
    changed_scene = {**FREE_SCENES[0], "shows": changed_showing}
    del changed_scene["purpose"]
    changed_purpose = "Make the opening action recognisable before the first word."

    producer.told(
        "Add a scene and move the opening moment.",
        ("add_scene", {"at": 4, "scene_plan": new_scene}),
        ("read_ad", {"scene": 4}),
        ("edit_scene", {"scene": 4, "scene_plan": {**new_scene, "purpose": new_purpose}}),
        ("edit_scene", {"scene": 1, "scene_plan": changed_scene}),
        ("read_ad", {"scene": 1}),
        ("edit_scene", {"scene": 1, "scene_plan": {**changed_scene, "purpose": changed_purpose}}),
        ("read_ad", {"scene": 1}),
        ("read_ad", {"scene": 4}),
        "The new opening and scene are ready.",
    )

    [added] = results_of("add_scene")
    assert added.startswith("Changed the plan:")
    assert "Code changed: Scene 4 had no purpose, so its shows words are used." in added
    filled, before, after, added_scene = results_of("read_ad")
    assert f"Purpose: {new_scene['shows']}" in filled
    assert changed_showing in before and PURPOSES[0] in before
    assert changed_purpose in after and PURPOSES[0] not in after
    assert new_purpose in added_scene


def test_the_purpose_can_change_after_the_recorded_filming_failures(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, a_plan())
    job = Job.objects.get()
    job.chosen_plan = {"idea": {"title": "A familiar morning", "seconds": 15}}
    job.save(update_fields=["chosen_plan"])
    scene = job.scenes.get(number=1)
    for _ in range(3):
        scene.steps.create(
            kind="scene_agent",
            tool_call=job.tool_calls.get(tool="write_plan"),
            status=SceneStep.Status.FINISHED,
            finished_at=timezone.now(),
            result="The scene has no usable clip and stays in the plan.",
        )
    purpose = "Make the opening feel like the viewer's own routine."

    producer.told(
        "Review the opening.",
        ("edit_scene", {"scene": 1, "scene_plan": {**FREE_SCENES[0], "purpose": purpose}}),
        ("read_ad", {"scene": 1}),
        "I checked the opening.",
    )

    assert purpose in results_of("read_ad")[-1]


def test_replanning_replaces_the_idea_and_keeps_the_purposes_of_kept_scenes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, a_plan())
    job = Job.objects.get()
    scene_ids = list(job.scenes.order_by("number").values_list("pk", flat=True))
    new_idea = "Start with the familiar gesture and reveal the lasting detail."
    kept = [
        dict(scene, same_as=number, purpose=None) for number, scene in enumerate(FREE_SCENES, 1)
    ]
    producer.told(
        "Keep the same shots and change how they fit together.",
        ("write_plan", with_plan_detail(a_plan() | {"idea": new_idea, "scenes": kept})),
        ("read_ad", {"scene": None}),
        "The plan now follows the new idea.",
    )

    assert "kept earlier scene 1" in results_of("write_plan")[-1]
    assert list(job.scenes.order_by("number").values_list("pk", flat=True)) == scene_ids
    (read,) = results_of("read_ad")
    snapshot = told_text(handoffs("produce")[-1])
    for answer in (read, snapshot):
        assert new_idea in answer and IDEA not in answer
        assert all(purpose in answer for purpose in PURPOSES)
