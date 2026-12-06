"""The Producer plans a product shot around a visible setting and movement."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.one_agent_filming import DEFAULT_PRODUCT_MOVEMENT
from gateway.fake import FakeModel, turn
from jobs.library import library_of
from jobs.models import Job

from .conftest import CLIP_PRODUCT_OK, ScriptedProducer, handoffs, recorded, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

SETTING = "On a stone shelf with light from the left, a sprig near the camera and tiles behind."
MOVEMENT = "A bright reflection crosses the rim from the left."


def product_scene(**changes: Any) -> dict[str, Any]:
    return free_scene(
        **({"product_setting": SETTING, "distance": "close", "plain_photo_reason": ""} | changes)
    )


def test_a_plain_shop_photo_saves_with_advice_and_a_drawn_scene_keeps_its_setting(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, free_plan(product_scene(start_photo=1))
    )
    assert (
        next(photo for photo in library_of(Job.objects.get()) if photo.number == 1).alone == "yes"
    )
    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 1 scene")
    advice = saved.split("These findings are advice")[1]
    assert "Scene 1" in advice
    assert all(way in advice for way in ("another shop photo", "draw", "plain_photo_reason"))
    no_place = product_scene(
        start_photo=1, plain_photo_reason="Preserve the label.", product_setting="", distance=None
    )
    producer.told("Try the label shot.", ("write_plan", free_plan(no_place)), "It needs a setting.")
    advice = results_of("write_plan")[-1].split("These findings are advice")[1]
    assert "Fill product_setting" in advice
    assert "Choose a distance" in advice
    producer.told(
        "Use the same view for a shorter cut.",
        ("edit_scene", {"scene": 1, "scene_plan": no_place | {"seconds": 4}}),
        "I shortened the cut.",
    )
    [retimed] = results_of("edit_scene")
    assert retimed.startswith("Changed the plan:")
    advice = retimed.split("These findings are advice")[1]
    assert "Fill product_setting" in advice and "Choose a distance" in advice
    assert Job.objects.get().scenes.get().seconds == 4
    producer.told(
        "Draw the shot in a place.",
        ("write_plan", free_plan(product_scene())),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert Job.objects.get().scenes.get().product_setting == SETTING
    assert SETTING in fake_model.turns_taken[-1].handoff.snapshot


def test_a_product_clip_fills_blank_movement_for_a_pinned_frame(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(product_scene()))
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("check_clip_product", CLIP_PRODUCT_OK)
    producer.told("Draw the shot.", draw(), "The picture is being drawn.")
    producer.steps.run_next()
    producer.told(
        "Preview the close frame.",
        ("show_close_frame", {"scene": 1, "closeness": 2}),
        turn(),
    )
    preview = ToolCall.objects.get(tool="show_close_frame")
    producer.told(
        "Film the shot.",
        film(product_movement="A hand raises the mug.", move="push in", close_frame=preview.pk),
        film(product_movement="", move="push in", close_frame=preview.pk),
        "Filming now.",
    )
    refused, started = results_of("film")
    assert "For a pinned move" in refused
    assert started.startswith("Started filming")
    assert f"Code filled product_movement: '{DEFAULT_PRODUCT_MOVEMENT}'" in started
    saved = ToolCall.objects.get(tool="film", answer="made")
    assert saved.arguments["product_movement"] == DEFAULT_PRODUCT_MOVEMENT
    assert any(
        DEFAULT_PRODUCT_MOVEMENT in text
        for _, text in recorded(api, producer.session_id, kind="film_arguments_fitted")
    )
    producer.steps.run_next()
    [sent] = handoffs("make_broll_clip")
    assert DEFAULT_PRODUCT_MOVEMENT in sent["prompt"]


def test_a_plain_photo_can_be_kept_for_detail_or_replaced_with_a_photo_in_a_place(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    photo = product_scene(
        start_photo=1, plain_photo_reason="The original pixels show the lettering."
    )
    write_through_chat(producer, fake_model, product_page_url, free_plan(photo))
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    job = Job.objects.get()
    job.product.library.filter(number=2).update(alone="no")
    producer.told(
        "Use another photo to set the scene.",
        ("edit_scene", {"scene": 1, "scene_plan": product_scene(start_photo=2)}),
        "The shot is updated.",
    )
    assert results_of("edit_scene")[-1].startswith("Changed the plan")
    assert job.scenes.get().start_photo == 2
    producer.told(
        "Add a detail of the product.",
        ("add_scene", {"at": 2, "scene_plan": product_scene(start_photo=1, distance="detail")}),
        "The plan needs a fix.",
    )
    [added] = results_of("add_scene")
    assert added.startswith("Changed the plan")
    assert "Scene 2 starts from a plain shop photo" in added.split("These findings are advice")[1]

    # A plan saved before these fields existed is still editable without reframing its shot.
    job.scenes.update(product_setting="", distance="")
    earlier = product_scene(start_photo=2, product_setting="", distance=None)
    producer.told(
        "Shorten the saved shot and try a different action.",
        ("edit_scene", {"scene": 1, "scene_plan": earlier | {"seconds": 4}}),
        (
            "edit_scene",
            {"scene": 1, "scene_plan": earlier | {"shows": "An open box waits behind it."}},
        ),
        "The shot is shorter. A new shot needs a setting.",
    )
    shortened, changed_view = results_of("edit_scene")[-2:]
    assert shortened.startswith("Changed the plan")
    assert changed_view.startswith("Changed the plan")
    advice = changed_view.split("These findings are advice")[1]
    assert "Fill product_setting" in advice and "Choose a distance" in advice


def test_repeating_the_same_photo_and_distance_is_advice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    photo = product_scene(
        start_photo=1, plain_photo_reason="The original pixels show the lettering."
    )
    write_through_chat(producer, fake_model, product_page_url, free_plan(photo, photo))
    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 2 scenes")
    assert (
        "Scenes 1 and 2 start from the same shop photo"
        in saved.split("These findings are advice")[1]
    )
    producer.told(
        "Use a different distance in the second shot.",
        ("write_plan", free_plan(photo, photo | {"distance": "detail"})),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told("Go ahead with the first picture.", draw(), "Drawing the starting frame.")
    producer.steps.run_next()
    shaded = photo | {"shows": "The same side in shade."}
    producer.told(
        "Keep the first scene and use another shot of that photo.",
        ("write_plan", free_plan(photo | {"same_as": 1}, shaded)),
        "The revised plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
    producer.told(
        "Go ahead and shorten the second scene.",
        ("edit_scene", {"scene": 2, "scene_plan": shaded | {"seconds": 4}}),
        "I shortened it.",
    )
    assert results_of("edit_scene")[-1].startswith("Changed the plan")


def test_plan_can_repeat_a_plain_view_and_filming_still_checks_the_owners_quote(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    photo = product_scene(start_photo=1)
    write_through_chat(producer, fake_model, product_page_url, free_plan(photo, photo))
    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 2 scenes")
    warnings = saved.split("These findings are advice")[1]
    assert "starts from a plain shop photo" in warnings
    assert "start from the same shop photo" in warnings
    assert all(
        (scene.owner_shot_quote, scene.owner_shot_permissions) == ("", 0)
        for scene in Job.objects.get().scenes.all()
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told("Prepare its starting frame.", draw(ad=1), "Drawing the starting frame.")
    producer.steps.run_next()
    producer.told("Use the planned framing.", film(ad=1, product_movement=""), "Filming the shot.")
    assert "Code filled product_movement" in results_of("film")[-1]
    producer.steps.run_held()
    still = "Keep scene 1 in ad 1 still and let only the camera move."
    producer.told(
        still, film(ad=1, product_movement="", owner_shot_quote=still), "Filming the shot."
    )
    assert results_of("film")[-1].startswith("Started filming")


def test_only_film_has_a_shot_quote_box(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(product_scene()))
    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    plan = tools["write_plan"].arguments.model_json_schema()["$defs"]["OneAgentReplannedScene"]
    filming = tools["film"].arguments.model_json_schema()
    assert "owner_shot_quote" not in plan["properties"]
    words = filming["properties"]["owner_shot_quote"]["description"]
    assert all(
        grant in words
        for grant in ("plain shop photo or plain background", "same view", "still shot")
    )
    assert "leave this empty" in words
