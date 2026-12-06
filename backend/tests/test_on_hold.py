"""After a Pause the work is on hold (spec #1183): the shop owner writing ends the pause but not
the hold. Until the producer calls resume with the owner's own words, every tool that starts
work is refused, a step that finishes is saved without a sound and wakes nobody, and no Nudge
is given. Driven through the chat, outside services faked."""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import producer_history, tasks
from agents.loop import (
    ON_HOLD_LINE,
    ON_HOLD_REFUSAL,
    PAUSE_NOTE_ENDS,
    PAUSE_NOTE_OPENS,
    PAUSED,
    RESUMED,
    SYSTEM_NOTE,
)
from agents.models import SystemNote, ToolCall
from agents.resume_tool import NOT_THEIR_WORDS
from agents.snapshot import ON_HOLD_STATE
from agents.tasks import FINISHED_ON_HOLD
from chat.models import Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from jobs.models import SceneStep

from .conftest import (
    READABLE,
    HeldSteps,
    chat,
    given_to_the_producer,
    producer_turns,
    results_of,
)
from .test_pause import (
    notes_given,
    pause,
    resume,
    scene_call,
    step_of,
    three_scenes_started,
)
from .test_send_now import send_now, write

pytestmark = [pytest.mark.django_db(transaction=True)]

__all__ = ["three_scenes_started"]


def on_hold(session_id: str) -> bool:
    return Session.objects.filter(pk=session_id, on_hold_since__isnull=False).exists()


def last_given(number: int) -> str:
    """The last item of the producer's conversation on its `number`th turn."""
    return str(given_to_the_producer(number)[-1].get("text"))


def snapshot_given(number: int) -> str:
    calls = ModelCall.objects.filter(purpose="produce").order_by("created_at", "id")
    return str(calls[number - 1].handoff["snapshot"])


def pictures_shown(api: APIClient, session_id: str) -> int:
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    return sum(len(message["attachments"]) for message in messages if message["role"] == "agent")


def test_a_making_tool_is_refused_on_hold_and_runs_once_resume_quotes_the_owner(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    pause(api, session_id)
    assert on_hold(session_id)
    turns = producer_turns()

    tool, arguments = scene_call(2, "Scene 2 shows the mug in use.")
    fake_model.respond(
        "produce",
        # Straight to the making tool: refused, the work is on hold.
        turn(calls=[(tool, arguments | {"why": ""})]),
        # Resume quoting the owner, then the same call: it runs.
        turn(
            calls=[
                resume("carry on with scene 2", "Scene 2 carries on; scene 3 is dropped."),
                scene_call(2, "Scene 2 shows the mug in use."),
            ]
        ),
        turn(says="Making scene 2's picture."),
    )
    say("Please carry on with scene 2.")

    *_, refused, started = results_of("draw_scene_picture")
    assert refused == f"Refused: {ON_HOLD_REFUSAL}"
    assert started.startswith("Started scene 2's starting picture")
    [carried_on] = results_of("resume")
    assert carried_on.startswith(RESUMED)
    # It lists what the Pause cancelled, to call again if still wanted.
    assert "scene 2's starting picture" in carried_on
    assert "scene 3's starting picture" in carried_on
    assert not on_hold(session_id)
    # One step for scene 2 started by the refused call's retry, none by the refusal.
    assert SceneStep.objects.filter(scene__number=2, status="running").count() == 1

    # Given the owner's message on hold, the on-hold line was the last thing it read, and the
    # every-turn state said the work is on hold.
    assert last_given(turns + 1) == f"{SYSTEM_NOTE} {ON_HOLD_LINE}"
    assert ON_HOLD_STATE in snapshot_given(turns + 1)
    assert ON_HOLD_STATE == "The work is on hold since the shop owner's Pause."
    assert "picks one of the options you offered, resume." in ON_HOLD_LINE
    assert "then call again what is still needed" not in ON_HOLD_LINE
    # After resume, no new line: the old one keeps its place, and the state no longer says it.
    given = [str(each.get("text")) for each in given_to_the_producer(turns + 3)]
    assert given.count(f"{SYSTEM_NOTE} {ON_HOLD_LINE}") == 1
    assert given[-1] != f"{SYSTEM_NOTE} {ON_HOLD_LINE}"
    assert ON_HOLD_STATE not in snapshot_given(turns + 3)


def test_resume_answers_when_not_on_hold_and_requires_the_owners_words_after_a_pause(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    notes = SystemNote.objects.filter(session_id=session_id).count()
    fake_model.respond(
        "produce", turn(calls=[resume("Make every scene")]), turn(says="Nothing is paused.")
    )
    say("How is it going?")
    assert results_of("resume") == ["The work is not on hold, so there was nothing to resume."]
    assert ToolCall.objects.get(tool="resume").answer == "made"
    assert not on_hold(session_id)
    assert SystemNote.objects.filter(session_id=session_id).count() == notes

    pause(api, session_id)
    fake_model.respond(
        "produce",
        # Words the owner wrote before the Pause, then words they never wrote.
        turn(calls=[resume("Make every scene")]),
        turn(calls=[resume("go ahead with everything")]),
        turn(says="Shall I carry on?"),
    )
    say("Let's talk about scene 3 first")

    assert results_of("resume")[1:] == [f"Refused: {NOT_THEIR_WORDS} Nothing was done."] * 2
    assert on_hold(session_id)


def test_a_step_that_finishes_on_hold_is_saved_silently_and_given_with_the_owners_next_word(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: _passes())
    fake_model.respond("produce", turn(says="Sure, what would you like to change?"))
    seen: dict[str, Any] = {}

    # The worker draws scene 1. While its paid drawing is out, the owner presses Pause and
    # then writes: the pause is over, the work is on hold, and the drawing is kept.
    def paused_and_written_during(name: str) -> None:
        asked_for = getattr(fake_model, name)

        def during(**asked: Any) -> Any:
            made = asked_for(**asked)
            if not seen:
                pause(api, session_id)
                say("Let's discuss the plan first")
                seen.update(
                    turns=producer_turns(),
                    chat=chat(api, session_id),
                    pictures=pictures_shown(api, session_id),
                )
            return made

        monkeypatch.setattr(fake_model, name, during)

    paused_and_written_during("draw")
    paused_and_written_during("edit")
    steps.run_next()
    assert seen

    assert not Session.objects.get(pk=session_id).paused_at
    assert on_hold(session_id)
    assert step_of(1).status == "finished"
    assert step_of(1).result.startswith(FINISHED_ON_HOLD)
    # Nothing in the chat, no picture, no producer turn.
    assert chat(api, session_id) == seen["chat"]
    assert pictures_shown(api, session_id) == seen["pictures"]
    assert producer_turns() == seen["turns"]
    assert Session.objects.get(pk=session_id).producer_running is False

    # The owner's next word starts a turn, which is given the result, marked as finished on
    # hold and not shown.
    fake_model.respond("produce", turn(says="Scene 1's picture is ready when you are."))
    say("What is finished?")
    assert any(
        FINISHED_ON_HOLD in str(each.get("text"))
        for each in given_to_the_producer(seen["turns"] + 1)
    )
    assert pictures_shown(api, session_id) == seen["pictures"]


def test_on_hold_no_nudge_is_given_and_a_worker_restart_starts_no_turn(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    session_id: str,
    say: Callable[..., None],
    settings: Settings,
) -> None:
    settings.PRODUCER_MOST_NUDGES = 2
    pause(api, session_id)
    tasks.wake_producer(session_id)
    fake_model.respond("produce", turn(says="Sure. Which scene worries you?"))
    turns = producer_turns()

    # The ad is unfinished, but the owner wants to talk: its answer ends the work, unnudged.
    say("Discuss with me first")
    assert producer_turns() == turns + 1
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()

    # A worker restart while the producer was marked running starts no turn either.
    Session.objects.filter(pk=session_id).update(producer_running=True)
    tasks.carry_on_after_the_worker_starts()
    assert producer_turns() == turns + 1
    assert Session.objects.get(pk=session_id).producer_running is False


def test_after_resume_a_finished_step_is_shown_and_wakes_the_producer(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    pause(api, session_id)
    fake_model.respond(
        "produce",
        turn(calls=[resume("go on"), scene_call(1, "Scene 1 opens the ad.")]),
        turn(says="Making scene 1's picture."),
    )
    say("ok, go on")
    turns = producer_turns()
    shown = pictures_shown(api, session_id)

    fake_model.answer_unscripted("check_scene_picture", lambda _: _passes())
    fake_model.respond("produce", turn(says="Scene 1's picture is ready."))
    steps.run_held()

    assert step_of(1).status == "finished"
    assert not step_of(1).result.startswith(FINISHED_ON_HOLD)
    assert pictures_shown(api, session_id) == shown + 1
    assert producer_turns() == turns + 1


def test_the_pause_note_says_the_work_is_on_hold_and_old_notes_lose_the_paused_promise(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    pause(api, session_id)
    fake_model.respond("produce", turn(says="What should change?"))
    say("Wait")

    [note] = [note for note in notes_given(producer_turns()) if PAUSE_NOTE_OPENS in note]
    assert note.endswith(PAUSE_NOTE_ENDS)
    assert PAUSED not in note

    old = SystemNote(
        kind=SystemNote.Kind.PAUSED,
        text="The shop owner pressed pause. Tools that start new work answer paused until they "
        "write. No step was waiting, so none was cancelled.",
    )
    assert producer_history.system_note(old) == (
        "The shop owner pressed pause. No step was waiting, so none was cancelled."
    )


def _passes() -> Any:
    from .test_scene_pictures import PICTURE_PASSES

    return PICTURE_PASSES


def test_a_change_alone_is_applied_on_hold_and_the_hold_stays_until_the_owner_says_go(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    pause(api, session_id)
    fake_model.respond(
        "produce",
        # A free change to the plan runs on hold; making does not.
        turn(calls=[("remove_scene", {"scene": 3, "owner_asked": True, "why": "Owner asked."})]),
        turn(calls=[scene_call(1, "Scene 1 opens the ad.")]),
        turn(says="Scene 3 is gone. Shall I carry on with the rest?"),
    )
    say("Drop scene 3")

    [removed] = results_of("remove_scene")
    assert not removed.startswith("Refused")
    assert results_of("draw_scene_picture")[-1] == f"Refused: {ON_HOLD_REFUSAL}"
    assert on_hold(session_id)

    fake_model.respond(
        "produce",
        turn(calls=[resume("yes, carry on"), scene_call(1, "Scene 1 opens the ad.")]),
        turn(says="Making scene 1's picture."),
    )
    say("yes, carry on")
    assert results_of("draw_scene_picture")[-1].startswith("Started scene 1's starting picture")


def test_a_second_pause_keeps_the_hold_from_the_first_and_wants_words_after_the_newest(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    pause(api, session_id)
    first = Session.objects.get(pk=session_id).on_hold_since
    fake_model.respond("produce", turn(says="Sure, let's talk."))
    say("Go on later, let's talk first")
    pause(api, session_id)
    assert Session.objects.get(pk=session_id).on_hold_since == first

    fake_model.respond(
        "produce",
        # Words from before the second Pause don't carry the work on; newer ones do.
        turn(calls=[resume("Go on later")]),
        turn(calls=[resume("ok now")]),
        turn(says="Carrying on."),
    )
    say("ok now")

    refused, carried_on = results_of("resume")
    assert refused == f"Refused: {NOT_THEIR_WORDS} Nothing was done."
    # It names what the first Pause cancelled too.
    assert "scene 2's starting picture" in carried_on
    assert "scene 3's starting picture" in carried_on


def test_a_restart_answers_an_owner_message_read_on_hold_but_never_answered(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    pause(api, session_id)
    fake_model.respond("produce", turn(says="Let's talk."))
    say("Discuss with me first")
    # The owner writes again; the producer gathers it and the worker stops before it answers.
    fake_model.respond("produce", turn(says="Scene 2 shows the mug in use."))
    message = Session.objects.get(pk=session_id).messages.create(
        role="user", text="What does scene 2 show?", seq=999
    )
    Session.objects.filter(pk=session_id).update(
        producer_read_up_to=message.seq, producer_running=True
    )
    turns = producer_turns()

    tasks.carry_on_after_the_worker_starts()

    assert producer_turns() == turns + 1


def test_a_link_the_owner_sends_on_hold_is_still_read(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    pause(api, session_id)
    fake_model.answer_unscripted("check_page", lambda _: READABLE)
    fake_model.respond("write_first_reply", {"text": "This is a mug. Ideas are on the way."})
    fake_model.respond("produce", turn(says="Here is what I found."))
    say(f"Make an ad for {product_page_url}")

    # Code reads the link the owner sent: their own action, not the producer starting work.
    [read] = results_of("read_page")
    assert not read.startswith("Refused")
    assert on_hold(session_id)


def test_send_now_on_a_message_waiting_through_the_pause_can_carry_the_work_on(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    # Written while the producer worked and before the Pause, so it waited through it; Send
    # now sends it after.
    waiting: list[int] = []

    def written_then_paused() -> None:
        waiting.append(write(api, session_id, "Go on with scene 2."))
        pause(api, session_id)

    fake_model.respond("produce", meanwhile(written_then_paused, turn(says="On it.")))
    say("How is it going?")
    assert on_hold(session_id)
    turns = producer_turns()
    fake_model.respond(
        "produce",
        turn(calls=[resume("Go on with scene 2"), scene_call(2, "Scene 2 shows the mug.")]),
        turn(says="Making scene 2's picture."),
    )

    send_now(api, session_id, waiting[0])

    assert last_given(turns + 1) == f"{SYSTEM_NOTE} {ON_HOLD_LINE}"
    assert results_of("resume")[-1].startswith(RESUMED)
    assert results_of("draw_scene_picture")[-1].startswith("Started scene 2's starting picture")
    assert not on_hold(session_id)
