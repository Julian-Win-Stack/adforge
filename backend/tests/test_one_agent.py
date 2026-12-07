from dataclasses import replace
from itertools import pairwise

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import tasks
from agents.loop import SHOWN_EARLIER, Tool
from agents.models import ToolCall
from agents.producer import PRODUCER
from chat.models import Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import ClipFailed, Image, StepFinished, ToolUse, TurnRequest
from jobs.clip_judge import MOST_PICTURES
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import HeldSteps, picture

pytestmark = pytest.mark.django_db(transaction=True)


class StartBackgroundWork(Tool):
    """Start the two background steps the test worker holds."""

    name = "start_background_work"

    def run(self, call: ToolCall) -> str:
        ad = Job.start(call.session)
        for number in (1, 2):
            scene = ad.scenes.create(number=number)
            step = scene.steps.create(kind=SceneStep.Kind.DRAW_SCENE_PICTURE, tool_call=call)
            tasks.run_scene_step.delay(step.pk)
        return "Started two steps."


@pytest.fixture
def background_steps(monkeypatch: pytest.MonkeyPatch, steps: HeldSteps) -> HeldSteps:
    """Keep the real chat, worker settlement and Producer wake. Replace the making work."""
    monkeypatch.setattr(
        tasks, "PRODUCER", replace(PRODUCER, tools=[*PRODUCER.tools, StartBackgroundWork])
    )
    return steps


def _background_results(request: TurnRequest) -> list[StepFinished]:
    return [each for each in request.handoff.conversation if isinstance(each, StepFinished)]


@pytest.mark.parametrize("first_fails", [False, True])
def test_when_background_work_finishes_the_right_chats_wake(
    api: APIClient,
    fake_model: FakeModel,
    background_steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    session_id: str,
    first_fails: bool,
) -> None:
    def make(step: SceneStep) -> ProducedItem | None:
        if first_fails and step.scene.number == 1:
            raise ClipFailed("Test step stopped.")
        return None

    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        tasks.StepWork(
            make=make,
            finished=lambda step, _: f"Finished work for scene {step.scene.number}.",
            shown=lambda *_: [],
        ),
    )
    fake_model.respond(
        "produce", turn(calls=[("start_background_work", {})]), turn(says="Making two scenes.")
    )
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "Make two scenes."})
    assert response.status_code == 201

    fake_model.respond("produce", turn())
    background_steps.run_next()
    assert len(fake_model.turns_taken) == 3
    [first] = _background_results(fake_model.turns_taken[-1])
    assert "scene 1" in first.text
    fake_model.respond("produce", turn())

    background_steps.run_next()
    assert len(fake_model.turns_taken) == 4
    first, second = _background_results(fake_model.turns_taken[-1])
    assert "scene 1" in first.text
    assert "scene 2" in second.text
    assert not Session.objects.get(pk=session_id).producer_running


def test_steps_that_finish_during_a_turn_arrive_together_on_the_next_turn(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    background_steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def finish_both() -> None:
        background_steps.run_held()
        assert len(fake_model.turns_taken) == 2

    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        tasks.StepWork(
            make=lambda _: None,
            finished=lambda step, _: f"Finished work for scene {step.scene.number}.",
            shown=lambda *_: [],
        ),
    )
    fake_model.respond(
        "produce",
        turn(calls=[("start_background_work", {})]),
        meanwhile(finish_both, turn()),
        turn(),
    )
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "Make two scenes."})

    assert response.status_code == 201
    assert len(fake_model.turns_taken) == 3
    first, second = _background_results(fake_model.turns_taken[-1])
    assert "scene 1" in first.text
    assert "scene 2" in second.text
    assert not Session.objects.get(pk=session_id).producer_running


@pytest.mark.parametrize("starts_second_ad", [False, True])
def test_pictures_keep_their_first_place_as_new_results_arrive(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    background_steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    starts_second_ad: bool,
) -> None:
    png = picture(8, 8, (215, 201, 182), "PNG")
    pictures = [
        Image(label=f"Frame {number}", key=file_store.save(f"frame-{number}.png", png))
        for number in range(MOST_PICTURES + 1)
    ]

    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        tasks.StepWork(
            make=lambda _: None,
            finished=lambda step, _: f"Finished work for scene {step.scene.number}.",
            shown=lambda *_: [],
            pictures=lambda step, _: pictures[:3] if step.scene.number == 1 else pictures[2:],
        ),
    )
    fake_model.respond(
        "produce",
        turn(calls=[("start_background_work", {})]),
        turn(),
    )
    url = f"/api/sessions/{session_id}/messages/"
    response = api.post(url, {"text": "Make two scenes."})
    assert response.status_code == 201

    def start_second_ad() -> None:
        Job.start(Session.objects.get(pk=session_id))

    next_turn = meanwhile(start_second_ad, turn()) if starts_second_ad else turn()
    fake_model.respond("produce", next_turn, turn())
    background_steps.run_next()
    background_steps.run_next()

    requests = fake_model.turns_taken
    for previous, current in pairwise(requests):
        prefix = previous.handoff.conversation
        assert current.handoff.conversation[: len(prefix)] == prefix

    request = requests[-1]
    first, second = _background_results(request)
    assert [shown.key for shown in first.pictures] == [frame.key for frame in pictures[:3]]
    assert [shown.key for shown in second.pictures] == [frame.key for frame in pictures[3:]]
    assert f"{pictures[2].label} {SHOWN_EARLIER}" in second.text
    assert [image.key for image in request.images] == [frame.key for frame in pictures]
    assert not first.text.startswith("Ad 1, scene 1:")
    assert second.text.startswith("Ad 1, scene 2:") is starts_second_ad


def test_a_single_result_can_still_be_read_by_page(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    background_steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    png = picture(8, 8, (215, 201, 182), "PNG")
    pictures = [
        Image(label=f"Frame {number}", key=file_store.save(f"frame-{number}.png", png))
        for number in range(1, MOST_PICTURES + 2)
    ]
    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        tasks.StepWork(
            make=lambda _: None,
            finished=lambda step, _: f"Finished work for scene {step.scene.number}.",
            shown=lambda *_: [],
            pictures=lambda step, _: pictures if step.scene.number == 1 else [],
        ),
    )
    fake_model.respond(
        "produce",
        turn(calls=[("start_background_work", {})]),
        meanwhile(background_steps.run_held, turn()),
        turn(),
    )
    url = f"/api/sessions/{session_id}/messages/"
    response = api.post(url, {"text": "Make two scenes."})
    assert response.status_code == 201

    first, second = _background_results(fake_model.turns_taken[-1])
    assert len(first.pictures) == len(pictures)
    assert not second.pictures
    reference = f"scene_step_{first.scene_step_id}"

    fake_model.respond(
        "produce",
        turn(calls=[("read_earlier_call", {"call_id": reference})]),
        turn(calls=[("read_earlier_call", {"call_id": f"{reference}_from_26"})]),
        turn(calls=[("read_earlier_call", {"call_id": f"{reference}_from_51"})]),
        turn(),
    )
    response = api.post(url, {"text": "Show every picture from the first result."})
    assert response.status_code == 201

    recovered = [
        next(
            each
            for each in reversed(request.handoff.conversation)
            if isinstance(each, ToolUse) and each.tool == "read_earlier_call"
        )
        for request in fake_model.turns_taken[-3:]
    ]
    assert f"{reference}_from_26" in recovered[0].result
    assert f"{reference}_from_51" in recovered[1].result
    assert all(not answer.pictures for answer in recovered)
    for answer, page in zip(
        recovered, (pictures[:25], pictures[25:50], pictures[50:]), strict=True
    ):
        assert [line for line in answer.result.splitlines() if line.endswith(SHOWN_EARLIER)] == [
            f"{frame.label} {SHOWN_EARLIER}" for frame in page
        ]


def test_fold_hides_old_step_pictures_and_keeps_the_result_that_just_finished(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    background_steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    settings.FOLD_PAST_SHARE_OF_WINDOW = 1
    png = picture(8, 8, (215, 201, 182), "PNG")
    images = {
        number: Image(label=f"Scene {number}", key=file_store.save(f"scene-{number}.png", png))
        for number in (1, 2)
    }
    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        tasks.StepWork(
            make=lambda _: None,
            finished=lambda step, _: f"Finished work for scene {step.scene.number}.",
            shown=lambda *_: [],
            pictures=lambda step, _: [images[step.scene.number]],
        ),
    )
    fake_model.respond("produce", turn(calls=[("start_background_work", {})]), turn())
    url = f"/api/sessions/{session_id}/messages/"
    assert api.post(url, {"text": "Make two scenes."}).status_code == 201

    fake_model.respond("produce", turn(), turn())
    background_steps.run_next()
    (first,) = _background_results(fake_model.turns_taken[-1])
    assert [shown.key for shown in first.pictures] == [images[1].key]
    settings.FOLD_PAST_SHARE_OF_WINDOW = 0
    background_steps.run_next()
    first, second = _background_results(fake_model.turns_taken[-1])
    assert [shown.key for shown in first.pictures] == [images[1].key]
    assert [shown.key for shown in second.pictures] == [images[2].key]
    assert first.scene_step_id is not None and second.scene_step_id is not None
    assert SceneStep.objects.get(pk=first.scene_step_id).pictures_hidden
    assert not SceneStep.objects.get(pk=second.scene_step_id).pictures_hidden

    settings.FOLD_PAST_SHARE_OF_WINDOW = 1
    reference = f"scene_step_{first.scene_step_id}"
    fake_model.respond(
        "produce", turn(calls=[("read_earlier_call", {"call_id": reference})]), turn()
    )
    assert api.post(url, {"text": "Show the first picture again."}).status_code == 201

    hidden, recent = _background_results(fake_model.turns_taken[-2])
    assert hidden.text.startswith(first.text)
    assert reference in hidden.text
    assert not hidden.pictures
    assert recent == second
    (read_again,) = [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.tool == "read_earlier_call"
    ]
    assert [shown.key for shown in read_again.pictures] == [images[1].key]
