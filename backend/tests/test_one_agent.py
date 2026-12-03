from dataclasses import replace

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import producer, tasks
from agents.loop import Tool
from agents.models import ToolCall
from chat.models import Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import ClipFailed, Image, StepFinished, ToolUse, TurnRequest
from jobs.clip_judge import MOST_PICTURES
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import HeldSteps, picture

pytestmark = pytest.mark.django_db(transaction=True)


def test_chat_uses_the_definition_it_was_created_with(
    api: APIClient, fake_model: FakeModel, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_chat = api.post("/api/sessions/", {}, format="json").json()["id"]
    settings.ONE_AGENT = True
    new_chat = api.post("/api/sessions/", {}, format="json").json()["id"]
    assert Session.objects.create().one_agent
    settings.ONE_AGENT = False

    # Make the two definitions distinguishable at the model boundary while their
    # production instructions and tools still match.
    new_definition = replace(
        producer.PRODUCER, instructions="Make the whole ad.", tools=producer.PRODUCER.tools[:1]
    )
    monkeypatch.setattr(producer, "ONE_AGENT_PRODUCER", new_definition, raising=False)

    fake_model.respond(
        "produce", turn(says="What are you selling?"), turn(says="What is the ad for?")
    )
    for chat in (legacy_chat, new_chat):
        response = api.post(f"/api/sessions/{chat}/messages/", {"text": "Help me make an ad."})
        assert response.status_code == 201

    legacy_request, new_request = fake_model.turns_taken
    assert [tool.name for tool in legacy_request.tools] == [
        tool.name for tool in producer.PRODUCER.tools
    ]
    assert new_request.instructions == new_definition.instructions
    assert [tool.name for tool in new_request.tools] == [tool.name for tool in new_definition.tools]


class StartBackgroundWork(Tool):
    """Start the two background steps the test worker holds."""

    name = "start_background_work"

    def run(self, call: ToolCall) -> str:
        ad = Job.start(call.session)
        for number in (1, 2):
            scene = ad.scenes.create(number=number)
            step = scene.steps.create(kind=SceneStep.Kind.STARTING_PICTURE, tool_call=call)
            tasks.run_scene_step.delay(step.pk)
        return "Started two steps."


@pytest.fixture
def background_steps(monkeypatch: pytest.MonkeyPatch, steps: HeldSteps) -> HeldSteps:
    """Keep the real chat, worker settlement and Producer wake. Replace the making work."""
    for definition, module in [("PRODUCER", tasks), ("ONE_AGENT_PRODUCER", producer)]:
        current = getattr(module, definition)
        monkeypatch.setattr(
            module, definition, replace(current, tools=[*current.tools, StartBackgroundWork])
        )
    return steps


def _background_results(request: TurnRequest) -> list[StepFinished]:
    return [each for each in request.handoff.conversation if isinstance(each, StepFinished)]


@pytest.mark.parametrize(
    ("chat_fixture", "first_fails", "wakes_at_once"),
    [
        ("one_agent_session_id", False, True),
        ("session_id", False, False),
        ("session_id", True, True),
    ],
)
def test_when_background_work_finishes_the_right_chats_wake(
    api: APIClient,
    fake_model: FakeModel,
    background_steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    chat_fixture: str,
    first_fails: bool,
    wakes_at_once: bool,
) -> None:
    chat = request.getfixturevalue(chat_fixture)

    def make(step: SceneStep) -> ProducedItem | None:
        if first_fails and step.scene.number == 1:
            raise ClipFailed("Test step stopped.")
        return None

    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.STARTING_PICTURE,
        tasks.StepWork(
            make=make,
            finished=lambda step, _: f"Finished work for scene {step.scene.number}.",
            shown=lambda *_: [],
        ),
    )
    fake_model.respond(
        "produce", turn(calls=[("start_background_work", {})]), turn(says="Making two scenes.")
    )
    response = api.post(f"/api/sessions/{chat}/messages/", {"text": "Make two scenes."})
    assert response.status_code == 201

    fake_model.respond("produce", turn())
    background_steps.run_next()
    assert len(fake_model.turns_taken) == 2 + int(wakes_at_once)
    if wakes_at_once:
        [first] = _background_results(fake_model.turns_taken[-1])
        assert "scene 1" in first.text
        fake_model.respond("produce", turn())

    background_steps.run_next()
    assert len(fake_model.turns_taken) == 3 + int(wakes_at_once)
    first, second = _background_results(fake_model.turns_taken[-1])
    assert "scene 1" in first.text
    assert "scene 2" in second.text
    assert not Session.objects.get(pk=chat).producer_running


def test_steps_that_finish_during_a_turn_arrive_together_on_the_next_turn(
    api: APIClient,
    one_agent_session_id: str,
    fake_model: FakeModel,
    background_steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def finish_both() -> None:
        background_steps.run_held()
        assert len(fake_model.turns_taken) == 2

    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.STARTING_PICTURE,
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
    response = api.post(
        f"/api/sessions/{one_agent_session_id}/messages/", {"text": "Make two scenes."}
    )

    assert response.status_code == 201
    assert len(fake_model.turns_taken) == 3
    first, second = _background_results(fake_model.turns_taken[-1])
    assert "scene 1" in first.text
    assert "scene 2" in second.text
    assert not Session.objects.get(pk=one_agent_session_id).producer_running


def test_fresh_results_share_the_picture_budget_and_dropped_pictures_can_be_seen_again(
    api: APIClient,
    one_agent_session_id: str,
    fake_model: FakeModel,
    background_steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    png = picture(8, 8, (215, 201, 182), "PNG")
    pictures = [
        Image(label=f"Frame {number}", key=file_store.save(f"frame-{number}.png", png))
        for number in range(MOST_PICTURES + 1)
    ]

    monkeypatch.setitem(
        tasks.STEP_WORK,
        SceneStep.Kind.STARTING_PICTURE,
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
        meanwhile(background_steps.run_held, turn()),
        turn(),
    )
    url = f"/api/sessions/{one_agent_session_id}/messages/"
    response = api.post(url, {"text": "Make two scenes."})
    assert response.status_code == 201

    request = fake_model.turns_taken[-1]
    first, second = _background_results(request)
    assert [shown.key for shown in first.pictures] == [pictures[0].key]
    assert [shown.key for shown in second.pictures] == [frame.key for frame in pictures[2:]]
    assert len(request.images) == MOST_PICTURES
    reference = f"scene_step_{first.scene_step_id}"
    assert reference in first.text

    fake_model.respond(
        "produce", turn(calls=[("read_earlier_call", {"call_id": reference})]), turn()
    )
    response = api.post(url, {"text": "Look at the first result again."})
    assert response.status_code == 201
    [read_again] = [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.tool == "read_earlier_call"
    ]
    assert [shown.key for shown in read_again.pictures] == [frame.key for frame in pictures[:3]]


def test_a_single_result_with_more_pictures_than_the_budget_can_be_read_by_page(
    api: APIClient,
    one_agent_session_id: str,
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
        SceneStep.Kind.STARTING_PICTURE,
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
    url = f"/api/sessions/{one_agent_session_id}/messages/"
    response = api.post(url, {"text": "Make two scenes."})
    assert response.status_code == 201

    first, second = _background_results(fake_model.turns_taken[-1])
    assert len(first.pictures) == MOST_PICTURES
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
    assert [shown.key for answer in recovered for shown in answer.pictures] == [
        frame.key for frame in pictures
    ]


def test_fold_hides_old_step_pictures_and_keeps_the_result_that_just_finished(
    api: APIClient,
    one_agent_session_id: str,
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
        SceneStep.Kind.STARTING_PICTURE,
        tasks.StepWork(
            make=lambda _: None,
            finished=lambda step, _: f"Finished work for scene {step.scene.number}.",
            shown=lambda *_: [],
            pictures=lambda step, _: [images[step.scene.number]],
        ),
    )
    fake_model.respond("produce", turn(calls=[("start_background_work", {})]), turn())
    url = f"/api/sessions/{one_agent_session_id}/messages/"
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
