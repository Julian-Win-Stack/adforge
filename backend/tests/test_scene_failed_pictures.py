"""A picture check reports its finding and leaves the filming choice to the scene agent."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from gateway.types import ToolUse, Turn
from jobs.models import ProducedItem

from .conftest import HeldSteps, facts_ok, handoffs, paid_for, recorded, results_of
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_agent_changes import change
from .test_scene_end_pictures import END_PICTURE
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)
FLOATS = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The object floats."}}
NO_LABEL = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The label is gone."}}
# Scene 2 is B-roll and scene 3 talking in the checked mug plan.
BROLL, TALKING = 2, 3


def draws(count: int) -> list[Turn]:
    """`count` turns of the scene agent drawing a new starting picture, each its own call."""
    return [turn(calls=[("draw_starting_picture", PICTURE_FORM)]) for _ in range(count)]


def start(fake_model: FakeModel, say: Callable[..., None], scene: int) -> None:
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": scene, "instruction": "Show use.", "quotes": ["go on"]}),
    )


@pytest.mark.parametrize("scene", [BROLL, TALKING], ids=["broll", "talking"])
def test_a_scene_films_its_first_failed_starting_picture_with_a_developer_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    scene: int,
) -> None:
    fake_model.respond("check_scene_picture", FLOATS)

    def film_after_reading_the_check() -> Turn:
        request = [r for r in fake_model.turns_taken if r.purpose == "scene_agent"][-1]
        (drawing,) = [
            item
            for item in request.handoff.conversation
            if isinstance(item, ToolUse) and item.tool == "draw_starting_picture"
        ]
        assert '"status": "failed"' in drawing.result
        assert "The object floats." in drawing.result
        return turn(calls=[("film", FILM)])

    fake_model.respond(
        "scene_agent",
        *draws(1),
        film_after_reading_the_check,
        turn(calls=[("give_up", {"reason": "This clip should have passed."})]),
    )
    start(fake_model, say, scene)
    run(fake_model, steps)

    assert paid_for().count("make_broll_clip") == 1, results_of("film")
    clip = ProducedItem.objects.get(kind="clip", scene__number=scene)
    picture = ProducedItem.objects.get(kind="starting_picture", scene__number=scene)
    assert clip.picture_id == picture.pk
    [notice] = [
        text
        for kind, text in _warnings(api, session_id)
        if kind == "failed_starting_picture_filmed"
    ]
    assert f"Scene {scene}" in notice
    assert f"starting picture {picture.pk}" in notice
    assert ("problem", notice) in recorded(api, session_id)
    assert not any(
        message["text"] == notice
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
    )


@pytest.mark.parametrize("scene", [BROLL, TALKING], ids=["broll", "talking"])
def test_a_scene_can_film_its_first_failed_end_picture(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    scene: int,
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES, NO_LABEL)
    fake_model.respond(
        "scene_agent",
        *draws(1),
        turn(calls=[("make_end_picture", END_PICTURE)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "This clip should have passed."})]),
    )
    start(fake_model, say, scene)
    run(fake_model, steps)

    assert "The label is gone." in results_of("make_end_picture")[0]
    [clip] = handoffs("make_broll_clip")
    end = ProducedItem.objects.get(kind="end_picture", scene__number=scene)
    assert clip["end_picture"] == end.file
    [notice] = [
        text for kind, text in _warnings(api, session_id) if kind == "failed_end_picture_filmed"
    ]
    assert f"Scene {scene}" in notice
    assert f"end picture {end.pk}" in notice
    assert ("problem", notice) in recorded(api, session_id)
    assert not any(
        message["text"] == notice
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
    )


def test_another_scenes_picture_cannot_be_filmed(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        *draws(1),
        turn(calls=[("give_up", {"reason": "Only drawing the picture for now."})]),
    )
    start(fake_model, say, TALKING)
    run(fake_model, steps)
    picture = ProducedItem.objects.get(kind="starting_picture", scene__number=TALKING)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("film", {**FILM, "picture": picture.pk})]),
        turn(calls=[("give_up", {"reason": "Need another picture."})]),
    )
    start(fake_model, say, BROLL)
    run(fake_model, steps)

    assert "Name a starting picture from this scene." in results_of("film")[0]
    assert "make_broll_clip" not in paid_for()


def test_a_legacy_call_with_two_picture_ids_is_refused_without_filming(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)

    def film_with_two_ids() -> Turn:
        first, second = ProducedItem.objects.filter(
            kind="starting_picture", scene__number=BROLL
        ).order_by("pk")
        return turn(
            calls=[
                ("film", {**FILM, "picture": first.pk, "closest_picture": second.pk, "reason": ""})
            ]
        )

    fake_model.respond(
        "scene_agent",
        *draws(2),
        film_with_two_ids,
        turn(calls=[("give_up", {"reason": "Need another picture."})]),
    )
    start(fake_model, say, BROLL)
    run(fake_model, steps)

    assert results_of("film")[0].startswith("Refused:")
    assert "make_broll_clip" not in paid_for()


def test_changing_the_action_adds_no_starting_or_end_picture_tries(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("fact_check", facts_ok(BROLL))
    end = ("make_end_picture", END_PICTURE)
    fake_model.respond(
        "scene_agent",
        *draws(6),
        *[turn(calls=[end]) for _ in range(6)],
        turn(calls=[change()]),
        turn(calls=[change()]),
        *draws(1),
        turn(calls=[end]),
        turn(calls=[("give_up", {"reason": "The new action could not be pictured."})]),
    )
    start(fake_model, say, BROLL)
    run(fake_model, steps)

    assert results_of("change_scene")[-1].startswith("The scene row changed:")
    assert paid_for().count("draw_scene_picture") == 6
    assert paid_for().count("make_end_picture") == 6
    for tool, kind in (("draw_starting_picture", "starting"), ("make_end_picture", "end")):
        refusal = results_of(tool)[-1]
        assert refusal.startswith(
            f"Refused: All 6 {kind}-picture tries of this run have been used."
        )
        assert "Film a usable picture you already have" in refusal


def _warnings(api: Any, session_id: str) -> list[tuple[str, str]]:
    return [
        (warning["kind"], warning["text"])
        for warning in api.get(f"/api/sessions/{session_id}/warnings/").json()
    ]
