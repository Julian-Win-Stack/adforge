"""The clip judge reads the original page evidence from the filmed starting picture."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import clip_judge, cut_and_send
from jobs.library import PAGE_VIEW_TIER
from jobs.models import Job, ProducedItem, Scene

from .conftest import ScriptedProducer, plan_for_scenes, recorded
from .library_photos import label, page_photo
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import BROLL_PLAN
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import free_plan_from

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("page_views_plan")]

PICK = 2
BACK_WORDS = "The mug from the back, a maker's stamp under the handle."
SIDE_WORDS = "The mug from its side, the handle on the right."
FRONT_PICK = {"library_item": 1, "take": "Copy the shape and glaze."}


@pytest.fixture
def page_views_plan(page_read: str, producer: ScriptedProducer, fake_model: FakeModel) -> None:
    """Save the product shots and on-camera speaker with the direct plan tools."""
    plan = free_plan_from(plan_for_scenes(BROLL_PLAN, product_photos=[1]))
    producer.told(
        "Plan the shot sequence.",
        ("write_plan", plan),
        ("create_person", {}),
        "The plan and portrait are ready.",
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def page_draw(
    scene: int = 2, *, picks: list[dict[str, Any]] | None = None
) -> tuple[str, dict[str, Any]]:
    return draw(
        scene,
        description="A hand holds the mug while tea is poured into it.",
        picks=[FRONT_PICK] if picks is None else picks,
    )


def _judged() -> ModelCall:
    return ModelCall.objects.get(purpose="check_clip_product")


@pytest.mark.parametrize("number", [2, 3], ids=["voice-over", "on-camera"])
def test_the_judge_gets_the_views_the_picture_was_drawn_with_and_the_colour_rule(
    number: int, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    job = Job.objects.get()
    back = page_photo(job, label("side", "back", "red", BACK_WORDS))
    producer.told("Draw the starting picture.", page_draw(number))
    producer.steps.run_held()

    # Evidence added later was not used to draw the picture now being filmed.
    side = page_photo(job, label("side", "side", "sage-green", SIDE_WORDS))
    scene = job.scenes.get(number=number)
    fake_model.respond("transcribe_line", {"text": scene.line})
    producer.told("Film that picture.", film(number))
    producer.steps.run_held()

    ad = cut_and_send.planned_colour(scene)
    first = job.product.library.get(number=1)
    back_file = job.product.library.get(number=back).file
    shown = {image["key"]: image["label"] for image in _judged().images}
    assert job.product.library.get(number=side).file not in shown
    assert shown[back_file].endswith(
        "Real product photo 2, an extra view from the page, sent to the picture model, not "
        "the video model. It shows: the product alone. This "
        "photo shows the "
        f"product in red; it shows the shape only. The ad's product is {ad}."
    )
    assert shown[first.file].endswith(
        "Real product photo 1, sent to the picture model, not the video model: The page photo "
        f"shows: {first.label.rstrip('.')} (side: {first.side}). What the agent asked for: "
        "Copy the shape and glaze."
    )
    [judge] = [request for request in fake_model.asked if request.purpose == "check_clip_product"]
    assert clip_judge.JUDGE_COLOUR_RULE in judge.instructions
    picture = ProducedItem.objects.get(kind="starting_picture", scene=scene)
    clip = ProducedItem.objects.get(kind="clip", scene=scene)
    assert picture.sent is not None and clip.sent is not None
    drawn_with = [p["library_number"] for p in picture.sent["photos"] if p.get("page_view")]
    assert back in drawn_with
    assert [(p["library_number"], p["tier"]) for p in clip.sent["picture_photos"]] == [
        (1, PICK),
        *((reference, PAGE_VIEW_TIER) for reference in drawn_with),
    ]


def test_a_clip_from_an_edited_picture_gets_the_views_the_edit_was_drawn_with_once(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    job = Job.objects.get()
    back = page_photo(job, label("side", "back", "sage-green", BACK_WORDS))
    producer.told("Draw the starting picture.", page_draw())
    producer.steps.run_held()
    producer.told(
        "Turn the mug towards the camera.",
        (
            "edit_scene_picture",
            {
                "scene": 2,
                "change": "Turn the mug towards the camera",
                "keep": ["The room and hand"],
            },
        ),
    )
    producer.steps.run_held()
    fake_model.respond("transcribe_line", {"text": job.scenes.get(number=2).line})
    producer.told("Film the edited picture.", film(2))
    producer.steps.run_held()

    edit = ProducedItem.objects.filter(kind="starting_picture", scene__number=2).latest("pk")
    clip = ProducedItem.objects.get(kind="clip", scene__number=2)
    assert clip.picture == edit and edit.sent is not None
    keys = [image["key"] for image in _judged().images]
    assert keys.count(job.product.library.get(number=back).file) == 1
    assert keys.count(job.product.library.get(number=1).file) == 1
    views = [p["file"] for p in edit.sent["photos"] if p.get("page_view")]
    assert set(views) <= set(keys)


def test_without_views_the_judges_instructions_are_unchanged(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    job = Job.objects.get()
    every_side = job.product.library.filter(alone="yes").values_list("number", flat=True)
    picks = [{"library_item": number, "take": "Copy the shape."} for number in every_side]
    producer.told("Draw from all the product sides.", page_draw(picks=picks))
    producer.steps.run_held()
    fake_model.respond("transcribe_line", {"text": job.scenes.get(number=2).line})
    producer.told("Film the starting picture.", film(2))
    producer.steps.run_held()

    clip = ProducedItem.objects.get(kind="clip", scene__number=2)
    assert clip.sent is not None
    assert {p["tier"] for p in clip.sent["picture_photos"]} == {PICK}
    [judge] = [request for request in fake_model.asked if request.purpose == "check_clip_product"]
    assert judge.instructions == clip_judge.check_words(clip_judge.PRODUCT_CHECK, scene=True)
    assert "an extra view from the page" not in str(_judged().images)


def test_a_view_the_library_no_longer_holds_is_left_out_of_the_judge_with_a_notice(
    fake_model: FakeModel, producer: ScriptedProducer, api: APIClient
) -> None:
    job = Job.objects.get()
    back = page_photo(job, label("side", "back", "sage-green", BACK_WORDS))
    back_file = job.product.library.get(number=back).file
    producer.told("Draw the starting picture.", page_draw())
    producer.steps.run_held()
    job.product.library.filter(number=back).delete()
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=2).line})
    producer.told("Film the starting picture.", film(2))
    producer.steps.run_held()

    clip = ProducedItem.objects.get(kind="clip", scene__number=2)
    assert clip.sent is not None
    assert back not in [p["library_number"] for p in clip.sent["picture_photos"]]
    assert back_file not in [image["key"] for image in _judged().images]
    assert (
        "problem",
        f"Scene 2's clip: the page's view {back} was left out of the clip judge, as the "
        "library no longer holds it.",
    ) in recorded(api, producer.session_id)
