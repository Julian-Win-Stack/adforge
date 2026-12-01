"""Producer references keep the scene's product-library provenance and owner exclusions."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from jobs.models import Scene

from .conftest import HeldSteps, handoffs, paid_for, results_of
from .test_producer_broll import calling, checked, made_ready, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import PICTURE_FORM

pytestmark = [pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize("version_kind", ["product_only", "recoloured"])
@pytest.mark.parametrize("tool", ["draw_starting_picture", "edit_starting_picture"])
def test_excluding_a_materialized_version_refuses_its_original_before_any_image_cost(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    version_kind: str,
    tool: str,
) -> None:
    from jobs.library import PictureLabel, ProductOnly, Recoloured, add_to_library, library_of
    from jobs.models import Job

    from .test_scene_pictures import PICTURE_PASSES

    selected = [{"item": 2, "take": "Copy the handle."}]
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "picks": selected})]),
        turn(calls=[("give_up", {"reason": "Need another view."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show use.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)
    job = Job.objects.get()
    original = next(item for item in library_of(job) if item.number == 2)
    label = PictureLabel.model_validate(
        original.model_dump(include=set(PictureLabel.model_fields))
    ).model_copy(update={"colour": "green", "alone": "yes"})
    source = (
        ProductOnly(of=original.number)
        if version_kind == "product_only"
        else Recoloured(of=original.number, colour=label.colour)
    )
    version = add_to_library(job, original.file, label, source)
    before = list(fake_model.edits_asked)

    fake_model.respond(
        "produce",
        turn(calls=[("set_references", {"scene": 2, "exclude": [version.number]})]),
        turn(says="I'll use another photo."),
    )
    say("Don't use that photo.")
    assert f"owner exclusions are {version.number}" in str(handoffs("produce")[-1])
    form = (
        {**PICTURE_FORM, "picks": selected}
        if tool == "draw_starting_picture"
        else {
            "keep": ["the room"],
            "change": "Make the handle clearer.",
            "anything_else": "not needed here",
            "picks": selected,
        }
    )
    fake_model.respond(
        "scene_agent",
        turn(calls=[(tool, form)]),
        turn(calls=[("give_up", {"reason": "Choose a different photo."})]),
    )
    calling(
        fake_model,
        say,
        (
            "pass_note",
            {
                "scenes": [
                    {
                        "scene": 2,
                        "instruction": "Use another photo for this scene.",
                        "quotes": ["Don't use that photo."],
                    }
                ]
            },
        ),
    )
    run(fake_model, steps)
    assert "Refused: An owner-excluded photo" in str(handoffs("scene_agent")[-1])
    assert fake_model.edits_asked == before
    assert paid_for().count("draw_scene_picture") == 1


def set_references(fake_model: FakeModel, say: Callable[..., None], **asked: Any) -> str:
    calling(fake_model, say, ("set_references", {"scene": 2, **asked}))
    return results_of("set_references")[-1]


def test_the_producer_can_choose_and_clear_scene_photos_without_filming(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    before = paid_for()
    pictures = [{"number": 1, "for": "state"}]
    answer = set_references(fake_model, say, pictures=pictures, exclude=[2])
    assert not answer.startswith("Refused:")
    scene = Scene.objects.get(number=2)
    assert scene.scene_pictures == pictures and scene.excluded == [2]

    conflict = set_references(fake_model, say, pictures=pictures, exclude=[1])
    assert "both a scene picture and excluded" in conflict
    retained_conflict = set_references(fake_model, say, exclude=[1])
    assert "both a scene picture and excluded" in retained_conflict
    scene.refresh_from_db()
    assert scene.scene_pictures == pictures and scene.excluded == [2]
    assert paid_for() == before and not steps.held

    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": "Need a new view."})]))
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show it.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)
    assert "1 (state)" in str(handoffs("scene_agent")[-1]["conversation"][0]["text"])

    answer = set_references(fake_model, say, pictures=[])
    assert not answer.startswith("Refused:")
    scene.refresh_from_db()
    assert scene.scene_pictures == [] and scene.excluded == [2]
    assert "make_broll_clip" not in paid_for()[len(before) :] and not steps.held


def test_exclusions_are_a_set_and_null_keeps_the_owners_list(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    say: Callable[..., None],
) -> None:
    answer = set_references(fake_model, say, exclude=[2, 1, 2])
    assert "owner exclusions are 1 and 2" in answer
    assert "video model receives only the scene's starting picture" in answer
    assert "front or look" not in answer
    assert "other sides" not in answer
    kept = set_references(fake_model, say, exclude=None)
    assert "owner exclusions are 1 and 2" in kept
    assert "Nothing changed" in kept
    assert "owner exclusions are none" in set_references(fake_model, say, exclude=[])


def test_an_unknown_exclusion_is_refused_before_any_scene_work(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    before = paid_for()
    answer = set_references(fake_model, say, exclude=[99999])
    assert answer.startswith("Refused:") and "99999" in answer
    assert not steps.held and paid_for() == before


def test_an_owner_excluded_photo_is_refused_by_the_scene_agents_draw(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    assert "owner exclusions are 1" in set_references(fake_model, say, exclude=[1])
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("give_up", {"reason": "Need a different view."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the action.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)
    assert "excluded photo cannot be picked" in str(results_of("draw_starting_picture"))
    assert "draw_scene_picture" not in paid_for()


def test_exclusions_are_refused_while_the_scene_agent_is_working(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show its use.", "quotes": ["Go on"]}),
    )
    answer = set_references(fake_model, say, exclude=[1])
    assert answer.startswith("Refused:") and "still being made" in answer
    assert len(steps.held) == 1


def test_a_talking_scenes_exclusion_is_kept_and_enforced_before_drawing(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    before = paid_for()
    calling(fake_model, say, ("set_references", {"scene": 1, "exclude": [1]}))
    assert "Scene 1's owner exclusions are 1" in results_of("set_references")[-1]
    assert paid_for() == before and not steps.held

    # A talking scene also draws from product photos; its agent must respect the exclusion.
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("give_up", {"reason": "Need a different product view."})]),
    )
    calling(
        fake_model,
        say,
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Show the product.", "quotes": ["Go on"]},
        ),
    )
    run(fake_model, steps)
    assert "excluded photo cannot be picked" in str(results_of("draw_starting_picture"))
    assert "draw_scene_picture" not in paid_for()
    assert "make_broll_clip" not in paid_for()
