"""Pausing cuts the producer's turn in flight, cancels queued scene work, keeps results from
paid work already in flight, and starts nothing until the owner writes. Code says so in the
chat; the producer hears which scenes were cancelled or kept with the owner's next message.
Driven through the chat."""

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.db import connection
from django.db.models.signals import pre_save
from django.utils import timezone
from rest_framework.test import APIClient

from agents import cut, one_agent_scenes, producer_scenes, tasks
from agents import pause as pause_module
from agents.loop import MID_WORK, ON_HOLD_LINE, SYSTEM_NOTE
from agents.models import SystemNote, ToolCall
from agents.pause import PAUSE_NOTE_OPENS, PAUSED_NOTICE
from agents.producer import PRODUCER
from chat.models import Session
from gateway.fake import FakeModel, meanwhile, turn
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import (
    HeldSteps,
    ScriptedProducer,
    chat,
    given_to_the_producer,
    paid_for,
    producer_turns,
    recorded,
    results_of,
    shop_owner,
)
from .test_producer_messages import what_the_user_said
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [pytest.mark.django_db(transaction=True)]


def pause(api: APIClient, session_id: str) -> dict[str, Any]:
    pressed = api.post(f"/api/sessions/{session_id}/pause/", {}, format="json")
    assert pressed.status_code == 200, pressed.json()
    answer: dict[str, Any] = pressed.json()
    return answer


def scene_call(scene: int, why: str) -> tuple[str, dict[str, Any]]:
    return (
        "draw_scene_picture",
        {
            "scene": scene,
            "real_size": "The whole mug, about a palm high.",
            "product_words": "none in view",
            "one_step_because": "no product",
            "description": why,
            "why": why,
        },
    )


def resume(words: str, carries_on: str = "The work carries on.") -> tuple[str, dict[str, Any]]:
    """The producer's call ending the hold, quoting the owner's `words`."""
    return (
        "resume",
        {"owner_words": words, "carries_on": carries_on, "why": "The owner said to go on."},
    )


def step_of(scene: int) -> SceneStep:
    return SceneStep.objects.filter(scene__number=scene).latest("id")


def taken_by_the_worker(scene: int) -> None:
    """The worker took scene `scene`'s step and is working on it, as run_scene_step marks it."""
    now = timezone.now()
    SceneStep.objects.filter(pk=step_of(scene).pk).update(taken_at=now, seen_at=now)


def paused_while_scene_1_draws(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker takes scene 1's step, and the owner presses Pause while its drawing's paid
    request is out: the step keeps that picture and finishes (#1186)."""
    pressed: list[bool] = []

    def pausing_during(name: str) -> None:
        asked_for = getattr(fake_model, name)

        def during(**asked: Any) -> Any:
            made = asked_for(**asked)
            if step_of(1).prompt and not pressed:
                pressed.append(True)
                pause(api, session_id)
            return made

        monkeypatch.setattr(fake_model, name, during)

    pausing_during("draw")
    pausing_during("edit")
    steps.run_next()
    assert pressed


def the_worker_carries_on(steps: HeldSteps) -> None:
    """The worker that took each step works on it to the end. Its held task stands for that
    same copy, so the claim marked by taken_by_the_worker is handed back to it first: any
    other copy of a step taken and alive quits (tests/test_one_copy_each.py)."""
    SceneStep.objects.filter(pk__in=steps.held).update(taken_at=None)
    steps.run_held()


def picture_paid_but_not_kept(fake_model: FakeModel) -> None:
    """A taken scene's real drawing checkpoint was paid before its worker stopped."""
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    not_kept = the_worker_stops(
        pre_save, ProducedItem, when=lambda item: item.kind == "starting_picture"
    )
    with not_kept, pytest.raises(WorkerStopped):
        tasks.run_scene_step(step_of(1).pk)
    # Its heartbeat stopped with its worker, so the copy handed out again may take it.
    gone = timezone.now() - timedelta(seconds=settings.STEP_DEAD_AFTER_SECONDS + 1)
    SceneStep.objects.filter(pk=step_of(1).pk).update(seen_at=gone)
    assert paid_for().count("draw_scene_picture") == 1
    assert not ProducedItem.objects.filter(kind="starting_picture").exists()


def notes_given(number: int) -> list[str]:
    return [
        each["text"]
        for each in given_to_the_producer(number)
        if each["kind"] == "step_finished" and each["text"].startswith(SYSTEM_NOTE)
    ]


def pause_note_given(number: int) -> str:
    """The newest note of a pause the producer was given on its `number`th turn."""
    return [note for note in notes_given(number) if PAUSE_NOTE_OPENS in note][-1]


@pytest.fixture
def three_scenes_started(
    fake_model: FakeModel, checked: None, steps: HeldSteps, say: Callable[..., None]
) -> None:
    """All three draws are queued before the worker takes any of them."""
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                scene_call(1, "Scene 1 opens the ad."),
                scene_call(2, "Scene 2 shows the mug in use."),
                scene_call(3, "Scene 3 closes on the price."),
            ]
        ),
        turn(says="I've started every scene's starting picture."),
    )
    say("Make every scene")


def test_pause_cancels_the_queued_steps_keeps_the_running_one_and_starts_nothing_until_the_owner_writes(  # noqa: E501
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    picture_paid_but_not_kept(fake_model)
    turns = producer_turns()

    assert pause(api, session_id)["paused"] is True

    # The queued two are cancelled, the taken one runs on.
    assert [step_of(scene).status for scene in (1, 2, 3)] == ["running", "cancelled", "cancelled"]
    # Code says so in the chat; the producer isn't woken to say it again.
    assert chat(api, session_id)[-1] == (
        "notice",
        f"{PAUSED_NOTICE} 1 step is still finishing, and what they make is saved.",
    )
    assert producer_turns() == turns

    # The running step finishes and is kept, silently: still no producer turn.
    steps.run_held()
    assert [step_of(scene).status for scene in (1, 2, 3)] == ["finished", "cancelled", "cancelled"]
    assert paid_for().count("draw_scene_picture") == 1
    assert ProducedItem.objects.filter(kind="starting_picture", scene__number=1).count() == 1
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is True
    assert producer_turns() == turns

    # The owner's message clears the pause. The producer reads the pause's note, which names
    # each step and what it was for, with the finished picture, and calls what is needed.
    fake_model.respond(
        "produce",
        turn(
            calls=[
                resume("Go on", "Scene 2 carries on, scene 3 is dropped."),
                scene_call(2, "The owner wants scene 2 after all."),
            ]
        ),
        turn(says="Making scene 2's picture again."),
    )
    say("Go on, but only scene 2")

    cancelled, running = pause_note_given(turns + 1).split("Still running")
    assert "scene 2's starting picture" in cancelled
    assert "Scene 2 shows the mug in use." in cancelled
    assert "scene 3's starting picture" in cancelled
    assert "Scene 3 closes on the price." in cancelled
    assert "scene 1's starting picture" not in cancelled
    assert "scene 1's starting picture" in running
    assert step_of(2).status == "running"
    assert results_of("draw_scene_picture")[-1].startswith("Started scene 2's starting picture")
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False


def test_a_pause_pressed_during_the_model_call_throws_its_reply_and_calls_away(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        meanwhile(
            lambda: pause(api, session_id),
            turn(
                says="Starting the music and scene 1 now.",
                calls=[
                    ("create_music", {"mood": "calm"}),
                    scene_call(1, "Scene 1 first."),
                    ("read_ad", {"scene": None, "why": "To check."}),
                ],
            ),
        ),
    )

    turns = producer_turns()
    say("Make the music and scene 1's picture")

    # Nothing of the cut turn is shown or run, not even a free call, and nothing follows.
    assert producer_turns() == turns + 1
    assert not ToolCall.objects.filter(
        tool__in=["create_music", "draw_scene_picture", "read_ad"]
    ).exists()
    assert ("agent", "Starting the music and scene 1 now.") not in chat(api, session_id)
    assert chat(api, session_id)[-1] == ("notice", PAUSED_NOTICE)
    assert "make_music" not in paid_for()
    assert not SceneStep.objects.exists()
    # A developer can see what was cut.
    [(_, cut_turn)] = recorded(api, session_id, kind="turn_cut")
    assert "Starting the music and scene 1 now." in cut_turn
    assert "create_music, draw_scene_picture, read_ad" in cut_turn
    # The pause's note tells the producer what didn't run, when it next works.
    note = SystemNote.objects.get(kind=SystemNote.Kind.PAUSED)
    assert "Not run because of the pause: create_music; draw_scene_picture for scene 1" in (
        note.text
    )
    assert note.read_at is None


def test_a_message_sent_right_after_the_pause_still_holds_the_turns_calls_until_both_are_read(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    def paused_then_written() -> None:
        pause(api, session_id)
        sent = api.post(
            f"/api/sessions/{session_id}/messages/",
            {"text": "Discuss the scenes with me first"},
            format="json",
        )
        assert sent.status_code == 201, sent.json()

    fake_model.respond(
        "produce",
        meanwhile(
            paused_then_written,
            turn(says="Drawing scene 1.", calls=[scene_call(1, "Scene 1 opens the ad.")]),
        ),
        turn(says="Sure. What should scene 1 show?"),
    )

    say("Make scene 1's picture")

    # The calls were chosen before the agent knew of the pause or the message that ended it,
    # so none runs and its reply isn't shown: the agent reads both first.
    assert results_of("draw_scene_picture") == []
    assert not SceneStep.objects.exists()
    assert ("agent", "Drawing scene 1.") not in chat(api, session_id)
    assert chat(api, session_id)[-1] == ("agent", "Sure. What should scene 1 show?")
    # Both are read on its next turn in the order they happened: the pause, then the message
    # with the line saying it came while the agent was working.
    # The work stays on hold, and the line saying so is the last thing it reads.
    *_, paused_note, line, held = notes_given(producer_turns())
    assert PAUSE_NOTE_OPENS in paused_note
    assert line == f"{SYSTEM_NOTE} {MID_WORK}"
    assert held == f"{SYSTEM_NOTE} {ON_HOLD_LINE}"
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False


def test_after_reading_the_pause_and_a_go_on_message_the_agent_calls_again_and_it_runs(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    def paused_then_written() -> None:
        pause(api, session_id)
        sent = api.post(
            f"/api/sessions/{session_id}/messages/", {"text": "Go on after all"}, format="json"
        )
        assert sent.status_code == 201, sent.json()

    fake_model.respond(
        "produce",
        meanwhile(paused_then_written, turn(calls=[scene_call(1, "Scene 1 opens the ad.")])),
        turn(calls=[resume("Go on after all"), scene_call(1, "Scene 1 opens the ad.")]),
        turn(says="Making scene 1's picture."),
    )

    say("Make scene 1's picture")

    [started] = results_of("draw_scene_picture")
    assert started.startswith("Started scene 1's starting picture")
    assert step_of(1).status == "running"


def test_a_pause_pressed_while_a_turns_calls_run_lets_the_running_one_finish_and_runs_no_more(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_ad = next(tool for tool in PRODUCER.tools if tool.name == "read_ad")
    reading = read_ad.run

    def pressed_while_reading(self: Any, call: ToolCall) -> Any:
        pause(api, session_id)
        return reading(self, call)

    monkeypatch.setattr(read_ad, "run", pressed_while_reading)
    why = "Scene 1 opens the ad."
    draw, arguments = scene_call(1, why)
    fake_model.respond(
        "produce",
        turn(
            says="Reading the ad, then drawing.",
            calls=[
                ("read_ad", {"scene": None, "why": why}),
                (draw, arguments | {"why": ""}),
                ("create_music", {"mood": "calm", "why": why}),
            ],
        ),
    )

    turns = producer_turns()
    say("Read the ad and make scene 1")

    # The reply was saved before the pause, so it stays; the running call finished; the
    # rest are answered as not run and start nothing; and no turn follows.
    assert ("agent", "Reading the ad, then drawing.") in chat(api, session_id)
    assert not results_of("read_ad")[0].startswith(("Refused", "Not run"))
    assert results_of("draw_scene_picture") == [cut.NOT_RUN]
    assert results_of("create_music") == [cut.NOT_RUN]
    assert not SceneStep.objects.exists()
    assert "make_music" not in paid_for()
    assert producer_turns() == turns + 1
    note = SystemNote.objects.get(kind=SystemNote.Kind.PAUSED)
    assert "Not run because of the pause: draw_scene_picture for scene 1; create_music" in (
        note.text
    )


def test_a_pause_stops_the_wait_on_a_model_call_that_never_returns(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
) -> None:
    asked = threading.Event()
    released = threading.Event()

    def never_answers() -> Any:
        asked.set()
        released.wait(30)
        return turn(says="Too late.")

    fake_model.respond("produce", never_answers)

    def sending() -> None:
        try:
            sent = api.post(
                f"/api/sessions/{session_id}/messages/", {"text": "Make my ad"}, format="json"
            )
            assert sent.status_code == 201, sent.json()
        finally:
            connection.close()

    turns = producer_turns()
    owner = threading.Thread(target=sending)
    owner.start()
    try:
        assert asked.wait(30)
        pressed = time.monotonic()
        pause(api, session_id)
        owner.join(timeout=10)
        # The producer stopped waiting within the bound, though the model never answered.
        assert not owner.is_alive()
        assert time.monotonic() - pressed < settings.CUT_POLL_SECONDS + 2
        assert Session.objects.get(pk=session_id).producer_running is False
    finally:
        released.set()
        owner.join(timeout=30)
    # The late answer is thrown away.
    deadline = time.monotonic() + 10
    while producer_turns() == turns and time.monotonic() < deadline:
        time.sleep(0.1)
    assert ("agent", "Too late.") not in chat(api, session_id)
    assert recorded(api, session_id, kind="turn_cut")


def test_a_pause_pressed_during_the_producers_last_turn_throws_its_reply_away(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        meanwhile(lambda: pause(api, session_id), turn(says="Nothing is left to make.")),
    )

    turns = producer_turns()
    read_before = Session.objects.get(pk=session_id).producer_read_up_to
    say("Anything left?")

    assert fake_model.left("produce") == 0
    assert producer_turns() == turns + 1
    assert ("agent", "Nothing is left to make.") not in chat(api, session_id)
    # The owner's message is waiting again: the turn that read it was thrown away.
    assert Session.objects.get(pk=session_id).producer_read_up_to == read_before


def test_a_waiting_message_stays_waiting_through_the_pause_and_is_read_in_order_after(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    url = f"/api/sessions/{session_id}/messages/"

    waiting: list[int] = []

    def written_then_paused() -> None:
        sent = api.post(url, {"text": "Make it warmer."}, format="json")
        assert sent.status_code == 201, sent.json()
        waiting.append(sent.json()["message"]["seq"])
        pause(api, session_id)

    fake_model.respond("produce", meanwhile(written_then_paused, turn(says="On it.")))
    turns = producer_turns()
    say("Make my ad")

    # The waiting message wasn't delivered by the pause: it can still be changed.
    assert producer_turns() == turns + 1
    edited = api.patch(
        f"{url}{waiting[0]}/", {"text": "Make it warmer and shorter."}, format="json"
    )
    assert edited.status_code == 200, edited.json()

    fake_model.respond("produce", turn(says="Warmer and shorter, then."))
    say("And keep the music")

    said = [str(text) for text in what_the_user_said(given_to_the_producer(producer_turns()))]
    assert said[-3:] == ["Make my ad", "Make it warmer and shorter.", "And keep the music"]


def test_a_step_the_chat_doesnt_follow_is_cancelled_with_no_notice(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("produce", turn(says="The old line's audio is queued."))
    say("Pause the work left from my earlier ad")
    # An authentic queued checkpoint from an earlier ad; its retired tool never runs.
    job = Job.objects.get()
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        tool="make_line_audio",
        call_id="historical-audio-before-pause",
        arguments={"scene": 1},
        result="Started scene 1's audio. It isn't made yet.",
        answer="made",
        finished_at=timezone.now(),
    )
    scene = job.scenes.get(number=1)
    SceneStep.objects.create(
        scene=scene,
        tool_call=call,
        kind=SceneStep.Kind.LINE_AUDIO,
        **SceneStep.snapshot(scene),
    )

    pause(api, session_id)

    assert step_of(1).status == "cancelled"
    # A line's audio is the producer's to judge: the shop owner isn't told of it.
    assert not [text for _, text in chat(api, session_id) if "cancelled by the pause" in text]


def test_steps_the_pause_cancelled_stay_cancelled_and_no_turn_runs_as_the_worker_starts_again(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
) -> None:
    picture_paid_but_not_kept(fake_model)
    pause(api, session_id)
    turns = producer_turns()

    tasks.carry_on_after_the_worker_starts()

    # The taken draw resumes while the two waiting draws stay cancelled.
    assert [step_of(scene).status for scene in (1, 2, 3)] == ["running", "cancelled", "cancelled"]
    the_worker_carries_on(steps)
    assert [step_of(scene).status for scene in (1, 2, 3)] == ["finished", "cancelled", "cancelled"]
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is True
    assert paid_for().count("draw_scene_picture") == 1
    # Neither the restart nor the finished step started the producer while paused.
    assert producer_turns() == turns
    assert Session.objects.get(pk=session_id).producer_running is False
    # The chat says once that each cancelled picture wasn't made, and never that it failed.
    texts = [text for _, text in chat(api, session_id)]
    assert sum("Scene 2's starting picture" in text for text in texts) == 1
    assert sum("Scene 3's starting picture" in text for text in texts) == 1


def test_a_cut_turns_unfinished_call_is_not_run_after_the_worker_restarts(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("produce", turn(says="Ready."))
    say("Get ready")
    session = Session.objects.get(pk=session_id)
    # The worker stopped while this call of the turn ran, then the owner paused.
    unfinished = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="draw_scene_picture",
        call_id="call-left-by-the-worker",
        arguments={"scene": 1, "description": "Scene 1 opens the ad."},
        why="Scene 1 opens the ad.",
        turn_stamp=session.cut_stamp,
    )
    pause(api, session_id)

    fake_model.respond("produce", turn(says="What next?"))
    say("Hold on")

    unfinished.refresh_from_db()
    assert unfinished.result == cut.NOT_RUN
    assert not SceneStep.objects.exists()
    assert "draw_scene_picture" not in paid_for()


def test_a_cut_turns_call_that_had_started_is_settled_after_the_worker_restarts(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("produce", turn(says="Ready."))
    say("Get ready")
    session = Session.objects.get(pk=session_id)
    # The worker stopped while this call of the turn ran, then the owner paused: what it
    # began isn't dropped, it is settled as any call left by a restart.
    started = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="read_ad",
        call_id="call-running-at-the-restart",
        arguments={"scene": None},
        why="To see where the ad stands.",
        turn_stamp=session.cut_stamp,
        started_at=timezone.now(),
    )
    pause(api, session_id)

    fake_model.respond("produce", turn(says="What next?"))
    say("Hold on")

    started.refresh_from_db()
    assert started.finished_at is not None
    assert started.result != cut.NOT_RUN


def test_a_scene_tool_of_a_cut_turn_starts_no_step_even_once_the_pause_has_ended(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool was let run, and the owner pauses and writes again while it starts its step:
    the pause is over, but the turn that asked for the step was cut."""
    starting = producer_scenes._start_step

    def paused_and_written_meanwhile(*args: Any, **kwargs: Any) -> SceneStep:
        pause(api, session_id)
        sent = api.post(f"/api/sessions/{session_id}/messages/", {"text": "Wait"}, format="json")
        assert sent.status_code == 201, sent.json()
        return starting(*args, **kwargs)

    monkeypatch.setattr(producer_scenes, "_start_step", paused_and_written_meanwhile)
    monkeypatch.setattr(one_agent_scenes, "_start_step", paused_and_written_meanwhile)
    fake_model.respond(
        "produce",
        turn(calls=[scene_call(1, "Scene 1 opens the ad.")]),
        turn(says="Waiting."),
    )

    say("Make scene 1")

    assert results_of("draw_scene_picture") == [f"Refused: {cut.NOT_RUN}"]
    assert not SceneStep.objects.exists()
    assert "draw_scene_picture" not in paid_for()


def test_the_chat_shows_the_pause_until_the_owner_writes_and_a_second_press_does_nothing_more(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False

    turns = producer_turns()
    pause(api, session_id)
    shown = chat(api, session_id)
    # The chat says so once, and the producer isn't woken.
    assert shown.count(("notice", PAUSED_NOTICE)) == 1
    assert producer_turns() == turns
    assert pause(api, session_id) == {"paused": True}

    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is True
    # No second note, notice or producer turn.
    assert chat(api, session_id) == shown
    assert producer_turns() == turns
    # Each cancelled picture's card is told it wasn't made.
    ended = [
        (message["level"], message["step"])
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        if message["step"] is not None and message["step"]["state"] == "not_made"
    ]
    assert ended == [
        ("info", {"ad": 1, "scene": scene, "kind": "starting_picture", "state": "not_made"})
        for scene in (1, 2, 3)
    ]

    fake_model.respond("produce", turn(says="What should change?"))
    say("Hold on, let me think")
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False


def test_a_step_started_as_the_pause_is_pressed_is_cancelled_by_it_never_paid_for(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scene tool was let run before the pause, and the pause is pressed, on another
    connection, while it starts its step."""
    pressed: list[threading.Thread] = []
    started = SceneStep.snapshot

    def pressed_meanwhile(scene: Any) -> dict[str, Any]:
        if not pressed:

            def pressing() -> None:
                try:
                    pause_module.pause(Session.objects.get(pk=session_id))
                finally:
                    connection.close()

            pressed.append(threading.Thread(target=pressing))
            pressed[0].start()
            # Long enough for the pause to commit, unless it waits for the step to start.
            pressed[0].join(timeout=2)
        return started(scene)

    monkeypatch.setattr(SceneStep, "snapshot", staticmethod(pressed_meanwhile))
    fake_model.respond(
        "produce",
        turn(calls=[scene_call(1, "Scene 1 opens the ad.")]),
        turn(says="Started scene 1's picture."),
    )

    say("Make scene 1")
    pressed[0].join(timeout=30)

    # Either refused, or started and then cancelled by the pause: never left to run.
    assert [step.status for step in SceneStep.objects.all()] in ([], ["cancelled"])
    steps.run_held()
    assert "draw_scene_picture" not in paid_for()


def test_the_poll_says_whether_the_pause_holds_and_a_message_sent_while_paused_ends_it(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
) -> None:
    def polled() -> str:
        return str(api.get(f"/api/sessions/{session_id}/messages/?after=0")["X-Session-Paused"])

    assert polled() == "false"
    pause(api, session_id)
    assert polled() == "true"

    fake_model.respond("produce", turn(says="Going on."))
    sent = api.post(f"/api/sessions/{session_id}/messages/", {"text": "Go on"}, format="json")

    assert sent.json()["session"]["paused"] is False
    assert polled() == "false"


def test_pausing_while_another_session_works_holds_and_cancels_but_starts_no_producer(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    session_id: str,
) -> None:
    working = Session.objects.create(owner=shop_owner())
    Session.objects.filter(pk=working.pk).update(producer_running=True)
    turns = producer_turns()

    pause(api, session_id)

    assert producer_turns() == turns
    assert [step_of(scene).status for scene in (1, 2, 3)] == ["cancelled"] * 3
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is True


def test_a_pause_with_nothing_waiting_or_running_tells_the_producer_so_with_the_next_message(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    turns = producer_turns()
    pause(api, session_id)
    assert producer_turns() == turns
    assert chat(api, session_id)[-1] == ("notice", PAUSED_NOTICE)

    fake_model.respond("produce", turn(says="What should I make?"))
    say("What now?")

    told = pause_note_given(producer_turns())
    assert "No step was waiting, so none was cancelled." in told
    assert "Still running: none." in told
    # The chat said it paused, so the producer doesn't.
    assert "don't say it again" in told


def test_the_pause_note_names_each_step_by_its_call_and_the_running_ones_oldest_first(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    taken_by_the_worker(1)
    taken_by_the_worker(2)
    pause(api, session_id)
    assert chat(api, session_id)[-1] == (
        "notice",
        f"{PAUSED_NOTICE} 2 steps are still finishing, and what they make is saved.",
    )

    fake_model.respond("produce", turn(says="What should change?"))
    say("Wait")

    cancelled, running = pause_note_given(producer_turns()).split("Still running")
    # The call that started it, with what it was asked.
    assert "draw_scene_picture {" in cancelled
    assert '"scene": 3' in cancelled
    assert '"description": "Scene 3 closes on the price."' in cancelled
    assert running.index("scene 1's starting picture") < running.index("scene 2's starting picture")


def test_while_paused_neither_a_finished_step_nor_a_nudge_starts_the_producer(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turns = producer_turns()

    # Scene 1's step finishes during the pause, which cancelled the other two.
    paused_while_scene_1_draws(api, session_id, fake_model, steps, monkeypatch)
    tasks.restart_dead_producers()
    tasks.wake_producer(session_id)

    assert [step_of(scene).status for scene in (1, 2, 3)] == ["finished", "cancelled", "cancelled"]
    assert producer_turns() == turns
    assert Session.objects.get(pk=session_id).producer_running is False


# --- Whole-build check C (spec #247 Testing Decisions, ticket #266) --------------------------


def test_the_scripted_producer_paused_with_two_steps_queued_and_one_running_re_calls_one_after(
    api: APIClient,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
) -> None:
    producer.told(
        "Make every scene",
        [
            scene_call(1, "Scene 1 opens the ad."),
            scene_call(2, "Scene 2 shows the mug in use."),
            scene_call(3, "Scene 3 closes on the price."),
        ],
        "I've started every scene's starting picture.",
    )
    picture_paid_but_not_kept(fake_model)
    paid = paid_for()
    turns = producer_turns()

    # The shop owner presses pause: code says so, and the producer isn't woken.
    assert pause(api, session_id)["paused"] is True
    assert producer_turns() == turns
    assert [step_of(scene).status for scene in (1, 2, 3)] == ["running", "cancelled", "cancelled"]

    # The running step finishes and is kept, silently; the cancelled steps are never worked on.
    producer.steps.run_held()
    assert [step_of(scene).status for scene in (1, 2, 3)] == ["finished", "cancelled", "cancelled"]
    assert producer_turns() == turns
    # The paid drawing is kept without paying again, and no clip starts while paused.
    assert paid_for() == paid
    assert paid_for().count("draw_scene_picture") == 1
    assert ProducedItem.objects.filter(kind="starting_picture", scene__number=1).count() == 1
    assert "make_broll_clip" not in paid_for()

    # The shop owner writes: the pause ends, the producer reads the note, which names each
    # step and what it was for, and re-calls the one still needed.
    producer.told(
        "Go on, but only scene 2",
        [resume("Go on"), scene_call(2, "The owner wants scene 2 after all.")],
        "Making scene 2's picture again.",
    )
    cancelled, running = pause_note_given(turns + 1).split("Still running")
    for scene, why in ((2, "Scene 2 shows the mug in use."), (3, "Scene 3 closes on the price.")):
        assert f"scene {scene}'s starting picture" in cancelled and why in cancelled
    assert "scene 1's starting picture" in running
    assert results_of("draw_scene_picture")[-1].startswith("Started scene 2's starting picture")
    assert step_of(2).status == "running"
    assert api.get(f"/api/sessions/{session_id}/").json()["paused"] is False
