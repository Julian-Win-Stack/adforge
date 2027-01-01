"""The Producer plans a product shot around a visible setting and movement."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.one_agent_filming import DEFAULT_PRODUCT_MOVEMENT
from agents.scene_prompts import VISIBLE_EVENT
from gateway.fake import FakeModel, turn
from jobs import plan_edits
from jobs.library import library_of
from jobs.models import Job
from jobs.plan_form import (
    PHOTO_DETAIL_FACT,
    PRODUCT_MOTION_FACT,
    REAL_PRODUCT_FACT,
    SceneWithPurpose,
)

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
        **(
            {"product_setting": SETTING, "distance": "close", "photo_showing_shot": "none"}
            | changes
        )
    )


def test_a_plain_photo_start_asks_for_its_place_and_light_and_a_drawn_scene_keeps_its_setting(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, free_plan(product_scene(start_photo=1))
    )
    job = Job.objects.get()
    assert next(photo for photo in library_of(job) if photo.number == 1).alone == "yes"
    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 1 scene")
    assert "starts from a plain shop photo" not in saved
    no_place = product_scene(start_photo=1, product_setting="", distance=None)
    producer.told("Try the label shot.", ("write_plan", free_plan(no_place)), "It needs a setting.")
    advice = results_of("write_plan")[-1].split("These findings are advice")[1]
    assert "Fill product_setting" in advice
    assert "place and light drawn around the real product" in advice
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
    assert job.scenes.get().seconds == 4
    job.product.library.filter(number=2).update(alone="no")
    producer.told(
        "Start from the photo of it on the shelf.",
        ("write_plan", free_plan(product_scene(start_photo=2, product_setting=""))),
        "The plan is saved.",
    )
    assert "Fill product_setting" not in results_of("write_plan")[-1]
    producer.told(
        "Draw the shot in a place.",
        ("write_plan", free_plan(product_scene(ends_on_end_picture="yes"))),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert job.scenes.get().product_setting == SETTING
    # Only a clothes ad keeps an answer in this box.
    assert job.scenes.get().ends_on_end_picture == ""


def test_a_drawn_product_shot_names_the_shop_photo_that_shows_it(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, free_plan(product_scene(photo_showing_shot=None))
    )
    [blank] = results_of("write_plan")
    assert blank.startswith("Refused: the plan has problems:")
    assert "Scene 1: Fill photo_showing_shot" in blank and '"none"' in blank
    job = Job.objects.get()
    assert not job.scenes.exists()
    shown = product_scene(photo_showing_shot=2)
    producer.told("Plan it from the shop's photos.", ("write_plan", free_plan(shown)), "Fixing.")
    unexplained = results_of("write_plan")[-1]
    assert unexplained.startswith("Refused: the plan has problems:")
    assert "Shop photo 2 shows this shot" in unexplained and "draw_reason" in unexplained
    assert not job.scenes.exists()
    reason = "A hand lifts the lid, which no photo shows."
    producer.told(
        "Draw it with the lid lifting.",
        ("write_plan", free_plan(shown | {"draw_reason": reason})),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    scene = job.scenes.get()
    assert (scene.photo_showing_shot, scene.draw_reason, scene.start_photo) == ("2", reason, None)
    read_back = plan_edits.scene_plan(scene)
    assert isinstance(read_back, SceneWithPurpose)
    assert (read_back.photo_showing_shot, read_back.draw_reason) == (2, reason)

    producer.told(
        "Shorten it.",
        (
            "edit_scene",
            {"scene": 1, "scene_plan": shown | {"photo_showing_shot": None, "seconds": 4}},
        ),
        ("edit_scene", {"scene": 1, "scene_plan": shown | {"photo_showing_shot": 3, "seconds": 4}}),
        "It is shorter.",
    )
    retimed, renamed = results_of("edit_scene")
    assert retimed.startswith("Changed the plan")
    assert renamed.startswith("Refused:") and "Shop photo 3 shows this shot" in renamed
    scene = job.scenes.get()
    assert (scene.photo_showing_shot, scene.draw_reason, scene.seconds) == ("2", reason, 4)

    # A changed scene that leaves both boxes empty keeps the earlier scene's choices.
    producer.told(
        "Make it a little longer.",
        (
            "write_plan",
            free_plan(
                product_scene(same_as=1, photo_showing_shot=None, shows="The lid lifts slowly.")
            ),
        ),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    kept = job.scenes.get()
    assert (kept.photo_showing_shot, kept.draw_reason) == ("2", reason)

    producer.told(
        "Start from the shop photo instead.",
        ("write_plan", free_plan(product_scene(start_photo=2, photo_showing_shot=None))),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert (job.scenes.get().start_photo, job.scenes.get().photo_showing_shot) == (2, "")
    producer.told(
        "Nothing shows this shot.",
        ("write_plan", free_plan(product_scene())),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert job.scenes.get().photo_showing_shot == "none"


def test_an_added_or_changed_product_shot_is_asked_and_a_retimed_one_is_not(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(product_scene()))
    job = Job.objects.get()
    # A shot saved before the box existed keeps its view when only its length changes.
    job.scenes.update(photo_showing_shot="")
    unasked = product_scene(photo_showing_shot=None)
    producer.told(
        "Shorten the shot.",
        ("edit_scene", {"scene": 1, "scene_plan": unasked | {"seconds": 4}}),
        "I shortened it.",
    )
    assert results_of("edit_scene")[-1].startswith("Changed the plan")
    producer.told(
        "Keep the shot and make it a little shorter.",
        ("write_plan", free_plan(unasked | {"same_as": 1, "seconds": 3})),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert job.scenes.get().seconds == 3
    producer.told(
        "Show it in the evening instead.",
        ("edit_scene", {"scene": 1, "scene_plan": unasked | {"product_setting": "At dusk."}}),
        "I need to name the photo.",
    )
    changed = results_of("edit_scene")[-1]
    assert changed.startswith("Refused:") and "Fill photo_showing_shot" in changed
    assert job.scenes.get().product_setting == SETTING
    producer.told(
        "Add a detail of the product.",
        ("add_scene", {"at": 2, "scene_plan": unasked | {"distance": "detail"}}),
        (
            "add_scene",
            {"at": 2, "scene_plan": unasked | {"distance": "detail", "start_photo": 1}},
        ),
        "The detail is added from the shop photo.",
    )
    refused, added = results_of("add_scene")
    assert refused.startswith("Refused:") and "Fill photo_showing_shot" in refused
    assert added.startswith("Changed the plan")
    assert job.scenes.count() == 2


def test_a_plan_call_with_the_retired_plain_photo_box_still_loads(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    # A call saved before the box was retired carries it. A worker restart validates a saved
    # call through this same path, so a fresh call with the old box stands in for the replay.
    archived = product_scene(start_photo=1, plain_photo_reason="Preserve the label.")
    write_through_chat(producer, fake_model, product_page_url, free_plan(archived))
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert Job.objects.get().scenes.get().start_photo == 1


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

    # A hand in the shot may be what moves: no default, and no refusal.
    job = Job.objects.get()
    assert job.chosen_plan is not None
    job.chosen_plan["plan_detail"]["scenes"][0]["hands"] = "A hand rests on the table."
    job.save(update_fields=["chosen_plan"])
    for movement in ("A hand raises the mug.", ""):
        producer.told(
            "Film it with the hand moving.",
            film(product_movement=movement, move="push in", close_frame=preview.pk),
            "Filming again.",
        )
        assert results_of("film")[-1].startswith("Started filming")
        saved = ToolCall.objects.filter(tool="film", answer="made").latest("pk")
        assert saved.arguments["product_movement"] == movement
        producer.steps.run_next()
    _, moved, blank = [each["prompt"] for each in handoffs("make_broll_clip")]
    assert f"{VISIBLE_EVENT}: A hand raises the mug." in moved
    assert DEFAULT_PRODUCT_MOVEMENT not in blank


def test_repeating_the_same_photo_and_distance_is_advice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    photo = product_scene(start_photo=1)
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
    assert "starts from a plain shop photo" not in warnings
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


def test_the_producer_is_told_a_drawn_product_is_not_the_real_one(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(product_scene()))
    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    plan = tools["write_plan"].arguments.model_json_schema()["$defs"]["OneAgentReplannedScene"]
    boxes = plan["properties"]
    assert "plain_photo_reason" not in boxes
    shown_by = boxes["photo_showing_shot"]["description"]
    assert REAL_PRODUCT_FACT in shown_by and "catalogue page" in shown_by
    assert "draw_reason" in boxes
    assert REAL_PRODUCT_FACT in tools["draw_scene_picture"].description


# --- A shot with people names the photo whose real product goes into it (#1656) ----------------

PERSON_REASON = "She turns the pendant in her fingers, a side no photo shows."
MIA = {"name": "Mia", "gender": "woman", "looks": "Dark curls", "voice": ""}


def person_scene(**changes: Any) -> dict[str, Any]:
    return free_scene(
        **(
            {
                "shows": "A woman wears the product by a window in morning light.",
                "people": ["Mia"],
                "photo_showing_shot": None,
                "draw_reason": "",
            }
            | changes
        )
    )


def test_a_new_shot_with_people_names_the_photo_its_real_product_comes_from_or_why_it_is_drawn(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, free_plan(person_scene(), cast=[MIA])
    )
    [blank] = results_of("write_plan")
    assert blank.startswith("Refused: the plan has problems:")
    assert (
        "Scene 1: Fill photo_showing_shot with the library number of the shop photo whose real "
        'product goes into this shot (use_shop_photo with real_product_in_scene), or "none" '
        "with draw_reason saying why it is drawn." in blank
    )
    job = Job.objects.get()
    assert not job.scenes.exists()

    producer.told(
        "Draw it.",
        ("write_plan", free_plan(person_scene(photo_showing_shot="none"), cast=[MIA])),
        "Fixing.",
    )
    unexplained = results_of("write_plan")[-1]
    assert unexplained.startswith("Refused: the plan has problems:")
    assert (
        "Scene 1: Fill draw_reason with why this shot is drawn rather than holding the shop's "
        "real product." in unexplained
    )
    assert not job.scenes.exists()

    producer.told(
        "Draw it with a reason.",
        (
            "write_plan",
            free_plan(
                person_scene(photo_showing_shot="none", draw_reason=PERSON_REASON), cast=[MIA]
            ),
        ),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert (job.scenes.get().photo_showing_shot, job.scenes.get().draw_reason) == (
        "none",
        PERSON_REASON,
    )

    producer.told(
        "Put the shop's real product in.",
        ("write_plan", free_plan(person_scene(photo_showing_shot=2), cast=[MIA])),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    scene = job.scenes.get()
    assert (scene.photo_showing_shot, scene.draw_reason, scene.start_photo) == ("2", "", None)


def test_a_shot_with_people_and_no_product_or_a_reused_one_is_not_asked(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(
            person_scene(product_motion="not shown"),
            person_scene(photo_showing_shot=2),
            cast=[MIA],
        ),
    )
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
    job = Job.objects.get()
    assert job.scenes.get(number=1).photo_showing_shot == ""
    # A scene kept from the saved plan is not asked again, even with the box blank.
    job.scenes.filter(number=2).update(photo_showing_shot="")
    producer.told(
        "Keep both scenes.",
        (
            "write_plan",
            free_plan(
                person_scene(product_motion="not shown", same_as=1),
                person_scene(same_as=2),
                cast=[MIA],
            ),
        ),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")


def test_the_plan_tells_what_the_shops_real_product_can_do_where_it_names_a_photo(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(product_scene()))
    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    plan = tools["write_plan"].arguments.model_json_schema()["$defs"]["OneAgentReplannedScene"]
    boxes = plan["properties"]
    shown_by = boxes["photo_showing_shot"]["description"]
    assert REAL_PRODUCT_FACT in shown_by
    assert PRODUCT_MOTION_FACT in shown_by and PHOTO_DETAIL_FACT in shown_by
    assert boxes["draw_reason"]["description"].endswith(PHOTO_DETAIL_FACT)
    assert boxes["product_motion"]["description"].endswith(PRODUCT_MOTION_FACT)
