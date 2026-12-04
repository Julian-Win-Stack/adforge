"""The Producer plans a product shot around a visible setting and movement."""

from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from jobs.library import library_of
from jobs.models import Job

from .conftest import CLIP_PRODUCT_OK, ScriptedProducer, handoffs, results_of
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


def test_a_plain_shop_photo_needs_a_reason_and_a_drawn_scene_keeps_its_setting(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, free_plan(product_scene(start_photo=1))
    )
    assert (
        next(photo for photo in library_of(Job.objects.get()) if photo.number == 1).alone == "yes"
    )
    [refusal] = results_of("write_plan")
    assert refusal.startswith("Refused:") and "Scene 1" in refusal
    assert all(way in refusal for way in ("another shop photo", "draw", "plain_photo_reason"))
    no_place = product_scene(
        start_photo=1, plain_photo_reason="Preserve the label.", product_setting=""
    )
    producer.told("Try the label shot.", ("write_plan", free_plan(no_place)), "It needs a setting.")
    assert "Fill product_setting" in results_of("write_plan")[-1]
    producer.told(
        "Draw the shot in a place.",
        ("write_plan", free_plan(product_scene())),
        "The plan is saved.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert Job.objects.get().scenes.get().product_setting == SETTING
    assert SETTING in fake_model.turns_taken[-1].handoff.snapshot


def test_a_product_clip_needs_a_visible_event_and_sends_it_to_filming(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(product_scene()))
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("check_clip_product", CLIP_PRODUCT_OK)
    producer.told("Draw the shot.", draw(), "The picture is being drawn.")
    producer.steps.run_next()
    producer.told(
        "Film the shot.", film(product_movement=""), film(product_movement=MOVEMENT), "Filming now."
    )
    declined, started = results_of("film")
    assert declined.startswith("Refused:") and "product_movement" in declined
    assert started.startswith("Started filming")
    producer.steps.run_next()
    [sent] = handoffs("make_broll_clip")
    assert MOVEMENT in sent["prompt"]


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
    assert "Scene 2 starts from a plain shop photo" in results_of("add_scene")[-1]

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
    assert "Fill product_setting" in changed_view


def test_a_product_shot_cannot_repeat_the_same_photo_and_distance(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    photo = product_scene(
        start_photo=1, plain_photo_reason="The original pixels show the lettering."
    )
    write_through_chat(producer, fake_model, product_page_url, free_plan(photo, photo))
    assert "Scenes 1 and 2 start from the same shop photo" in results_of("write_plan")[-1]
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


def test_the_owners_quoted_shot_can_repeat_their_photo_and_keep_their_requested_framing(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    quote = "Use the same plain shop photo from the same angle for both shots."
    photo = product_scene(start_photo=1, owner_shot_quote=quote)
    plan = ("write_plan", free_plan(photo, photo))
    write_through_chat(producer, fake_model, product_page_url, plan[1])
    assert "Quote the owner's exact request" in results_of("write_plan")[-1]
    aside = "The plain shop photo has a soft shadow."
    unrequested = photo | {"owner_shot_quote": aside}
    producer.told(aside, ("write_plan", free_plan(unrequested)), "We need a plan for the shot.")
    assert "Quote the owner's exact request" in results_of("write_plan")[-1]
    scoped = "Use the plain photo for scene 1 in ad 1."
    different_scene = photo | {"owner_shot_quote": scoped}
    producer.told(
        scoped,
        ("write_plan", free_plan(product_scene(), different_scene)),
        "The request was for scene one.",
    )
    assert "Quote the owner's exact request for this shot" in results_of("write_plan")[-1]
    job = Job.objects.get()
    assert job.session is not None
    Job.start(job.session)
    producer.told(
        "Plan the other ad.",
        ("write_plan", free_plan(different_scene, ad=2)),
        "The request was for the first ad.",
    )
    assert "Quote the owner's exact request for this shot" in results_of("write_plan")[-1]
    plan[1]["ad"] = 1
    producer.told(quote, plan, "The requested shots are planned.")
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told("Prepare its starting frame.", draw(ad=1), "Drawing the starting frame.")
    producer.steps.run_next()
    producer.told("Use the planned framing.", film(ad=1, product_movement=""), "We need movement.")
    assert "Fill product_movement" in results_of("film")[-1]
    still = "Keep scene 1 in ad 1 still and let only the camera move."
    producer.told(
        still, film(ad=1, product_movement="", owner_shot_quote=still), "Filming the shot."
    )
    assert results_of("film")[-1].startswith("Started filming")


def test_the_owner_can_request_the_same_angle_twice_without_a_camera_only_clip(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    first = product_scene(start_photo=1, plain_photo_reason="Keep the fine print readable.")
    write_through_chat(producer, fake_model, product_page_url, free_plan(first, product_scene()))
    quote = "I'd like the same angle twice."
    producer.told(
        quote,
        ("write_plan", free_plan(first, first | {"owner_shot_quote": quote})),
        "The two views are planned.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
