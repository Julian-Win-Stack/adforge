"""draw_product_shots' first-shot match (spec #1688 part 16.7): every later shot of a call sends
the first shot's final picture last in its first call, for the table, props and light, waiting
for it while it is drawn. Outside services faked; the wait is patched small, never slept."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents import product_shots
from agents.scene_agent import page_views
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs.models import Scene, SceneStep

from .conftest import HeldSteps, handoffs, recorded, results_of
from .test_draw_product_shots import (
    HAND,
    LEMON,
    bare_key,
    drawn,
    sent_record,
    shots,
    six_scenes,  # noqa: F401 - the fixture
    starting_pictures,
    touched,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Each wait between looks, recorded instead of slept."""
    slept: list[float] = []
    monkeypatch.setattr(product_shots, "MATCH_LOOK_SECONDS", 0.001)
    monkeypatch.setattr(product_shots, "MATCH_WAIT_SECONDS", 0.05)
    monkeypatch.setattr("agents.product_shots.sleep", slept.append)
    return slept


def first_calls() -> dict[int, dict[str, Any]]:
    return {
        request["details"]["scene"]: request for request in handoffs(product_shots.SHOT_PURPOSE)
    }


def final_of(scene: int, purpose: str) -> str:
    call = ModelCall.objects.get(
        purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED, handoff__details__scene=scene
    )
    assert isinstance(call.output, dict)
    return str(call.output["file"])


def matched(request: dict[str, Any], picture: str) -> bool:
    """Whether a first call sends `picture` last, with the match line naming its number."""
    number = len(request["pictures"])
    return (
        request["pictures"][-1] == picture
        and product_shots.MATCH_LINE.format(number=number) in request["prompt"].splitlines()
    )


def no_match_line(request: dict[str, Any]) -> bool:
    return "an earlier shot of this same ad" not in request["prompt"]


@pytest.mark.usefixtures("six_scenes", "sleeps")
def test_later_shots_send_the_first_shots_bare_picture_last_when_nothing_is_added(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched("nothing", HAND, LEMON))

    calls = first_calls()
    first = final_of(1, product_shots.SHOT_PURPOSE)
    assert no_match_line(calls[1])
    assert first not in calls[1]["pictures"]
    assert matched(calls[2], first)
    assert matched(calls[3], first)
    assert sorted(starting_pictures()) == [1, 2, 3]


@pytest.mark.usefixtures("six_scenes", "sleeps")
def test_the_first_shots_added_picture_is_the_one_matched_when_something_is_added(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched(HAND, "nothing", LEMON))

    calls = first_calls()
    added = final_of(1, product_shots.ADD_PURPOSE)
    assert added == starting_pictures()[1].file
    assert added != bare_key(starting_pictures()[1])
    assert matched(calls[2], added)
    assert matched(calls[3], added)


@pytest.mark.usefixtures("six_scenes", "sleeps")
def test_the_match_is_never_a_sent_photo_and_never_goes_to_the_add_call(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched("nothing", HAND, LEMON))

    first = final_of(1, product_shots.SHOT_PURPOSE)
    for add in handoffs(product_shots.ADD_PURPOSE):
        assert first not in add["pictures"]
        assert no_match_line(add)
    pictures = starting_pictures()
    for scene in (2, 3):
        sent = {photo["file"] for photo in sent_record(pictures[scene])["photos"]}
        assert first not in sent


@pytest.mark.usefixtures("six_scenes", "sleeps")
def test_six_shots_all_match_the_first(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2, 3, 4, 5, 6))

    calls = first_calls()
    assert len({request["details"]["group"] for request in calls.values()}) == 1
    first = final_of(1, product_shots.SHOT_PURPOSE)
    assert no_match_line(calls[1])
    for scene in range(2, 7):
        assert matched(calls[scene], first)


@pytest.mark.usefixtures("six_scenes")
def test_with_the_first_shots_call_refused_later_shots_are_drawn_without_it(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    sleeps: list[float],
) -> None:
    fake_model.respond(product_shots.SHOT_PURPOSE, BlockedBySafetyFilter("content_policy"))
    drawn(fake_model, say, steps, shots(1, 2, 3))

    calls = first_calls()
    assert no_match_line(calls[2]) and no_match_line(calls[3])
    assert sorted(starting_pictures()) == [2, 3]
    assert not sleeps
    # Only the first shot's own refusal is told; nothing about the match.
    later = SceneStep.objects.filter(
        tool_call__tool=product_shots.SHOT_TOOL, scene__number__in=[2, 3]
    )
    assert {step.status for step in later} == {SceneStep.Status.FINISHED}
    assert not any("earlier shot" in str(said) for said in recorded(api, session_id))
    assert not any("earlier shot" in result for result in results_of("draw_product_shots"))


@pytest.mark.usefixtures("six_scenes")
def test_a_later_shot_waits_while_the_first_is_drawn_then_matches_it(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second shot is taken before the first: it looks, waits, and once the first shot is
    drawn (here while it waits) it sends that picture."""
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    first_step = steps.held.pop(0)

    def first_drawn_meanwhile(_: float) -> None:
        sleeps.append(_)
        if len(sleeps) == 2:
            steps.held.insert(0, first_step)
            steps.run_next()

    monkeypatch.setattr("agents.product_shots.sleep", first_drawn_meanwhile)
    steps.run_held()

    assert len(sleeps) >= 2
    assert matched(first_calls()[2], final_of(1, product_shots.SHOT_PURPOSE))


@pytest.mark.usefixtures("six_scenes")
def test_a_later_shot_draws_without_it_when_the_time_is_up(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, sleeps: list[float]
) -> None:
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    steps.held.pop(0)  # the first shot is never taken
    steps.run_held()

    assert sleeps and set(sleeps) == {product_shots.MATCH_LOOK_SECONDS}
    assert no_match_line(first_calls()[2])
    assert sorted(starting_pictures()) == [2]


@pytest.mark.usefixtures("six_scenes")
def test_with_the_first_shots_step_ended_without_a_picture_later_shots_do_not_wait(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, sleeps: list[float]
) -> None:
    """Refused before any paid call, failed or cancelled: no model call failed, yet nothing
    more will come, so the later shots draw at once without it."""
    fake_model.respond("produce", turn(calls=[shots(1, 2, 3)]))
    say("Draw the product shots.")
    first_step = steps.held.pop(0)
    SceneStep.objects.filter(pk=first_step).update(status=SceneStep.Status.FAILED)
    steps.run_held()

    assert not sleeps
    assert not ModelCall.objects.filter(handoff__details__scene=1).exists()
    calls = first_calls()
    assert no_match_line(calls[2]) and no_match_line(calls[3])
    assert sorted(starting_pictures()) == [2, 3]


@pytest.mark.usefixtures("six_scenes", "sleeps")
def test_with_the_reference_limit_reached_the_match_is_left_out(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One product photo and the owner's photo fill a limit of two: shot 2 is still drawn,
    without the first shot's picture, and nothing is refused."""
    monkeypatch.setattr(page_views, "MOST_PICTURES", 2)
    Scene.objects.filter(number=2).update(scene_pictures=[{"number": 2, "for": "content"}])
    drawn(fake_model, say, steps, shots(1, 2))

    second = first_calls()[2]
    assert len(second["pictures"]) == 2
    assert no_match_line(second)
    assert sorted(starting_pictures()) == [1, 2]


@pytest.mark.usefixtures("six_scenes", "sleeps")
def test_a_redo_of_a_later_shot_matches_the_first_shots_newest_picture(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    from .test_draw_product_shots import redo

    drawn(fake_model, say, steps, shots(1, 2))
    drawn(fake_model, say, steps, redo((1, "Turn the handle left.")))
    drawn(fake_model, say, steps, redo((2, "Closer.")))

    newest = handoffs(product_shots.SHOT_PURPOSE)[-1]
    assert newest["details"]["scene"] == 2
    assert matched(newest, starting_pictures()[1].file)


@pytest.mark.usefixtures("six_scenes")
def test_a_failed_attempt_of_the_first_shot_keeps_the_wait_and_its_picture_is_taken(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first shot's step still runs and one attempt of its call failed (the gateway tries
    a picture again): the later shot keeps waiting and takes the picture when it comes."""
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    first_step = SceneStep.objects.get(pk=steps.held.pop(0))
    group = first_step.tool_call.arguments["wide"]["group"]
    ModelCall.objects.create(
        session=first_step.tool_call.session,
        job=first_step.tool_call.job,
        tool_call=first_step.tool_call,
        purpose=product_shots.SHOT_PURPOSE,
        provider="openai",
        model="picture",
        attempt=1,
        duration_ms=1,
        handoff={"prompt": "", "pictures": [], "details": {"group": group, "scene": 1}},
        outcome=ModelCall.Outcome.FAILED,
        error="OutsideServiceDown: 500",
    )

    def first_drawn_meanwhile(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            steps.held.insert(0, first_step.pk)
            steps.run_next()

    monkeypatch.setattr("agents.product_shots.sleep", first_drawn_meanwhile)
    steps.run_held()

    assert len(sleeps) >= 2
    assert matched(first_calls()[2], final_of(1, product_shots.SHOT_PURPOSE))
