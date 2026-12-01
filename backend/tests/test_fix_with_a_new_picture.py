"""A clip the judge failed is fixed with a new picture, not new words (#408), through the chat,
faking only outside services."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn
from jobs.notices import warnings_for_ad

from .conftest import HeldSteps, handoffs, results_of
from .test_clip_judge import product
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_end_pictures import END_PICTURE
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

START = ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]})
DRAW = ("draw_starting_picture", PICTURE_FORM)


def film_pictures() -> list[list[str]]:
    """The labels of the pictures each film call handed back, oldest first."""
    from agents.models import ToolCall

    return [
        [picture["label"] for picture in pictures]
        for pictures in ToolCall.objects.filter(tool="film")
        .order_by("created_at", "id")
        .values_list("pictures", flat=True)
    ]


def test_filming_again_with_the_same_picture_posts_a_developer_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from jobs.models import AgentFixTry, Job

    fake_model.respond("check_clip_product", failing(FLOATS))
    fake_model.respond(
        "scene_agent",
        turn(calls=[DRAW]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("film", {"form": {**FILM["form"], "camera": "The phone tracks the hand"}})]),
    )
    calling(fake_model, say, START)
    run(fake_model, steps)

    failed, passed = results_of("film")
    assert "It fails." in failed
    assert FLOATS in failed
    assert passed.splitlines()[-2] == "It passes."
    first, second = AgentFixTry.objects.order_by("number")
    assert first.picture_id == second.picture_id
    # The failed try's own starting picture comes back with its frames.
    assert any(f"starting picture {first.picture_id}" in label for label in film_pictures()[0])
    [again] = [
        warning
        for warning in warnings_for_ad(Job.objects.get())
        if warning.get("kind") == "same_picture_filmed_again"
    ]
    assert f"Scene 2: starting picture {first.picture_id} is filmed again" in again["text"]
    assert "(try 1)" in again["text"]


def test_an_end_picture_on_the_same_start_is_filmed_after_a_judge_fail(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from jobs.models import Job

    fake_model.respond("check_clip_product", product("fail", "The mug stays empty."))
    fake_model.respond(
        "scene_agent",
        turn(calls=[DRAW]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("make_end_picture", END_PICTURE)]),
        turn(calls=[("film", FILM)]),
    )
    calling(fake_model, say, START)
    run(fake_model, steps)

    failed, passed = results_of("film")
    assert "It fails." in failed
    assert "It passes." in passed
    clips = handoffs("make_broll_clip")
    assert len(clips) == 2
    assert not any(
        warning.get("kind") == "same_picture_filmed_again"
        for warning in warnings_for_ad(Job.objects.get())
    )
