"""A B-roll scene cannot film a failed picture. A talking scene can use a fallback."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from gateway.types import Turn
from jobs.models import ProducedItem

from .conftest import HeldSteps, facts_ok, handoffs, paid_for, recorded, results_of
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_agent_changes import change
from .test_scene_end_pictures import END_PICTURE
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)
NEVER = "A B-roll scene cannot film a failed picture."
FLOATS = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The object floats."}}
NO_LABEL = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The label is gone."}}
# Scene 2 is B-roll and scene 3 talking in the checked mug plan.
BROLL, TALKING = 2, 3


def closest(scene: int) -> Callable[[], Turn]:
    """The scene agent filming its first failed starting picture as the closest one."""

    def call() -> Turn:
        picture = ProducedItem.objects.filter(
            kind="starting_picture", scene__number=scene
        ).earliest("version")
        return turn(
            calls=[
                (
                    "film",
                    {
                        **FILM,
                        "closest_picture": picture.pk,
                        "reason": "Its shape is the closest to the photos.",
                    },
                )
            ]
        )

    return call


def draws(count: int) -> list[Turn]:
    """`count` turns of the scene agent drawing a new starting picture, each its own call."""
    return [turn(calls=[("draw_starting_picture", PICTURE_FORM)]) for _ in range(count)]


def start(fake_model: FakeModel, say: Callable[..., None], scene: int) -> None:
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": scene, "instruction": "Show use.", "quotes": ["go on"]}),
    )


def test_a_broll_scene_is_refused_its_closest_failed_picture_and_nothing_is_paid(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: FLOATS)
    fake_model.respond(
        "scene_agent",
        *draws(6),
        closest(BROLL),
        turn(calls=[("give_up", {"reason": "Every picture failed."})]),
    )
    start(fake_model, say, BROLL)
    run(fake_model, steps)
    assert results_of("film") == [f"Refused: {NEVER} Nothing was done."]
    assert "make_broll_clip" not in paid_for()
    assert not ProducedItem.objects.filter(kind="clip").exists()


def test_a_broll_scene_is_refused_its_failed_end_picture_once_its_tries_are_used_up(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES, *([NO_LABEL] * 6))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        *[turn(calls=[("make_end_picture", END_PICTURE)]) for _ in range(5)],
        turn(calls=[("film", FILM)]),
        turn(calls=[("make_end_picture", END_PICTURE)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "Every end picture failed."})]),
    )
    start(fake_model, say, BROLL)
    run(fake_model, steps)
    tried, refused = results_of("film")
    # With end-picture tries left, the agent is told to make it again, as before.
    assert "make it again" in tried
    assert refused == f"Refused: {NEVER} Nothing was done."
    assert paid_for().count("make_end_picture") == 6
    assert "make_broll_clip" not in paid_for()
    assert not any(kind == "failed_end_picture_filmed" for kind, _ in _warnings(api, session_id))


def test_a_talking_scene_films_its_closest_failed_picture_with_a_developer_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: FLOATS)
    fake_model.respond(
        "scene_agent",
        *draws(6),
        closest(TALKING),
        turn(calls=[("give_up", {"reason": "This clip should have passed."})]),
    )
    start(fake_model, say, TALKING)
    run(fake_model, steps)
    assert paid_for().count("make_broll_clip") == 1, results_of("film")
    clip = ProducedItem.objects.get(kind="clip", scene__number=TALKING)
    first = ProducedItem.objects.filter(kind="starting_picture", scene__number=TALKING)
    assert clip.picture_id == first.earliest("version").pk
    assert any("closest failed picture" in text for _, text in recorded(api, session_id))
    assert any(kind == "closest_picture_filmed" for kind, _ in _warnings(api, session_id))


def test_a_talking_scene_films_its_last_failed_end_picture_with_a_developer_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES, *([NO_LABEL] * 6))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        *[turn(calls=[("make_end_picture", END_PICTURE)]) for _ in range(6)],
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "This clip should have passed."})]),
    )
    start(fake_model, say, TALKING)
    run(fake_model, steps)
    [clip] = handoffs("make_broll_clip")
    last = ProducedItem.objects.filter(kind="end_picture").latest("version")
    assert clip["end_picture"] == last.file
    [notice] = [
        text for kind, text in _warnings(api, session_id) if kind == "failed_end_picture_filmed"
    ]
    assert f"end picture {last.pk}" in notice
    assert "all 6 end-picture tries" in notice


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
