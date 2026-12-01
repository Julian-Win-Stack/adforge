"""Cohesion findings through the chat, with outside models scripted."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from gateway.fake import FakeModel, turn
from jobs import notices
from jobs.models import Job, ProducedItem, Product, Scene

from .conftest import HeldSteps, facts_ok, handoffs, paid_for, recorded
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_agent_changes import GIVE_UP, change, result_of

pytestmark = pytest.mark.django_db(transaction=True)


def started(fake_model: FakeModel, say: Callable[..., None], scene: int = 2) -> None:
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": scene, "instruction": "Make it.", "quotes": ["go on"]}),
    )


def test_a_starting_picture_can_use_a_reference_outside_the_plans_product_photos(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

    Job.objects.update(product_photos=[1])
    Product.objects.update(
        product_name="Stoneware Mug",
        brand="Kiln & Co",
        real_size="8 fl oz mug",
        real_size_estimated=True,
        product_behaviour="The mug holds hot or cold drinks.",
    )
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    only_the_side = {**PICTURE_FORM, "picks": [{"item": 2, "take": "Copy the handle."}]}
    beside_the_side = {
        **PICTURE_FORM,
        "picks": [{"item": 2, "take": "Copy the handle."}, {"item": 1, "take": "The glaze."}],
    }
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", only_the_side)]),
        turn(calls=[("draw_starting_picture", beside_the_side)]),
        GIVE_UP,
    )
    started(fake_model, say)
    run(fake_model, steps)

    intro = handoffs("scene_agent")[0]["conversation"][0]["text"]
    assert "Name: Stoneware Mug." in intro
    assert "Brand: Kiln & Co." in intro
    assert "Product photos: library item 1." in intro
    assert "8 fl oz mug (an estimate from the photos)" in intro
    assert "The mug holds hot or cold drinks." in intro
    pictures = list(ProducedItem.objects.filter(kind="starting_picture").order_by("version"))
    assert len(pictures) == 2
    first, second = pictures
    assert first.sent is not None and second.sent is not None
    assert first.sent["photos"][0]["library_number"] == 2
    assert [photo.get("library_number") for photo in second.sent["photos"]][:2] == [2, 1]
    assert paid_for().count("draw_scene_picture") == 2


def mismatch(reason: str) -> dict[str, str]:
    return {"decision": "mismatch", "reason": reason}


NEW_LINE = "This mug holds three hundred and fifty millilitres of your favourite tea."


def test_a_mismatched_change_is_saved_and_the_scene_agent_gets_the_finding(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    Job.objects.update(product_photos=[1])
    planned = Scene.objects.get(number=2).shows
    action = "A hand sets both mugs on a shelf."
    reason = "It shows two mugs, scene 3 one."
    fake_model.respond("check_scene_cohesion", mismatch(reason))
    fake_model.respond("fact_check", facts_ok(2))

    def changed() -> Any:
        assert Scene.objects.get(number=2).shows == action
        return GIVE_UP

    fake_model.respond(
        "scene_agent",
        turn(calls=[change(line=NEW_LINE, shows=action)]),
        changed,
    )
    started(fake_model, say)
    run(fake_model, steps)

    assert result_of(1).startswith("The scene row changed")
    assert reason in result_of(1)
    assert handoffs("fact_check")[-1]["lines"][0]["shows"] == action
    [asked] = handoffs("check_scene_cohesion")
    assert asked["new_action"] == action
    assert [scene["number"] for scene in asked["other_scenes"]] == [1, 3]
    assert asked["product_photos"][0].startswith("1. ")
    assert asked["real_size"] == "350 ml"
    assert any(level == "problem" and reason in note for level, note in recorded(api, session_id))
    # The give-up puts the planned action back.
    assert Scene.objects.get(number=2).shows == planned


def test_a_change_of_line_alone_is_not_checked_against_the_other_scenes(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    shows = Scene.objects.get(number=2).shows
    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond(
        "scene_agent",
        turn(calls=[change(line=NEW_LINE, shows=shows, broll_kind="does a job")]),
        GIVE_UP,
    )
    started(fake_model, say)
    run(fake_model, steps)

    assert "The scene row changed" in result_of(1)
    assert not handoffs("check_scene_cohesion")


def test_a_cohesion_check_that_gives_no_answer_lets_the_change_through_with_a_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond("check_scene_cohesion", *[OutsideServiceDown("Azure answered 503")] * 8)
    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond(
        "scene_agent",
        turn(calls=[change(line=NEW_LINE, shows="A hand sets the mug on a shelf.")]),
        GIVE_UP,
    )
    started(fake_model, say)
    run(fake_model, steps)

    assert result_of(1).startswith("The scene row changed")
    assert (
        "problem",
        "The cohesion check didn't answer for scene 2's new action (OutsideServiceDown), so "
        "it goes through unchecked.",
    ) in recorded(api, session_id)


def test_a_starting_picture_is_drawn_without_product_photos_the_owner_excluded_with_a_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

    Job.objects.update(product_photos=[1])
    Scene.objects.filter(number=2).update(excluded=[1])
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    side = {**PICTURE_FORM, "picks": [{"item": 2, "take": "Copy the handle."}]}
    fake_model.respond("scene_agent", turn(calls=[("draw_starting_picture", side)]), GIVE_UP)
    started(fake_model, say)
    run(fake_model, steps)

    assert ProducedItem.objects.filter(kind="starting_picture").count() == 1
    assert (
        "problem",
        "Scene 2's starting picture was drawn without the plan's product photos (1): the "
        "owner excluded them for this scene or the library no longer holds them.",
    ) in recorded(api, session_id)
    assert notices.NO_PRODUCT_PHOTO_TO_PICK.for_owner is False
