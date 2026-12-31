"""The Producer is given everything in the order it really happened to it, and that order
never changes afterwards: an item it hasn't been given yet comes after everything it was
given or made itself, and an owner message that arrived while it was working carries one
line from the app saying so (spec #1183, ticket #1185). Driven through the chat, with the
model scripted."""

import importlib
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.apps import apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from rest_framework.test import APIClient

from agents import loop
from agents.loop import MID_WORK, ON_HOLD_LINE, SYSTEM_NOTE
from agents.models import ToolCall
from agents.pause import PAUSE_NOTE_OPENS
from agents.producer import PRODUCER
from chat.models import Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from jobs.models import SceneStep

from .conftest import (
    READABLE,
    HeldSteps,
    a_producer_last_beat,
    given_to_the_producer,
    owners_back,
    producer_turns,
    without_fact_notes,
)
from .test_pause import pause, scene_call
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [pytest.mark.django_db(transaction=True)]

THE_LINE = f"{SYSTEM_NOTE} {MID_WORK}"
PAUSED = ("pause", "")
HOLD = ("hold", "")


def send(api: APIClient, session_id: str, text: str) -> None:
    sent = api.post(f"/api/sessions/{session_id}/messages/", {"text": text}, format="json")
    assert sent.status_code == 201, sent.json()


def as_read(given: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """A turn's conversation as who said what: the owner, the Producer, a tool call (by its
    tool), the mid-work line, the pause note, or another note from the app (by its first
    words)."""
    shown: list[tuple[str, str]] = []
    # The changing facts told once (#1423) are left out: they never start a turn.
    for each in without_fact_notes(given):
        if each["kind"] == "said":
            shown.append((each["by"], each["text"]))
        elif each["kind"] == "tool_use":
            shown.append(("tool", each["tool"]))
        elif each["text"] == THE_LINE:
            shown.append(("line", ""))
        elif each["text"].removeprefix(SYSTEM_NOTE).strip().startswith(PAUSE_NOTE_OPENS):
            shown.append(PAUSED)
        elif each["text"] == f"{SYSTEM_NOTE} {ON_HOLD_LINE}":
            shown.append(HOLD)
        else:
            shown.append(("note", each["text"].removeprefix(SYSTEM_NOTE).strip()[:40]))
    return shown


def the_same_item(item: dict[str, Any]) -> tuple[object, ...]:
    """What makes an item of a turn's conversation that item: a tool call is its call, a step's
    result or a note with pictures is its row, anything else is what it says."""
    if item["kind"] == "tool_use":
        return ("tool_use", item["call_id"])
    for row in ("scene_step_id", "system_note_id"):
        if item.get(row) is not None:
            return (row, item[row])
    return (item["kind"], item.get("by"), item["text"])


def starts_with_the_turn_before(number: int) -> bool:
    """Whether turn `number`'s conversation begins with turn `number - 1`'s, item for item."""
    before = [the_same_item(each) for each in given_to_the_producer(number - 1)]
    now = [the_same_item(each) for each in given_to_the_producer(number)]
    return now[: len(before)] == before


def test_a_pause_and_a_message_sent_while_the_producer_decides_come_after_its_calls_pause_first(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    def paused_then_written() -> None:
        pause(api, session_id)
        send(api, session_id, "Continue with your work.")

    fake_model.respond(
        "produce",
        meanwhile(paused_then_written, turn(calls=[scene_call(1, "Scene 1 opens the ad.")])),
        turn(says="Carrying on with scene 1."),
    )
    say("Make scene 1's picture")
    deciding = producer_turns() - 1

    # The turn that decided saw neither, and the pause cut it: its call never ran. On the next
    # turn both come after the owner's ask, the pause first, as it happened, and the message
    # carries the mid-work line.
    assert not SceneStep.objects.exists()
    after = as_read(given_to_the_producer(deciding + 1))
    # The work is on hold, so the line saying the message decides comes last.
    assert after[-5:] == [
        ("user", "Make scene 1's picture"),
        PAUSED,
        ("line", ""),
        ("user", "Continue with your work."),
        HOLD,
    ]
    assert after.count(("user", "Continue with your work.")) == 1

    fake_model.respond("produce", turn(says="Noted."))
    send(api, session_id, "Thanks.")

    # The turn after keeps that order, and adds the owner's next message last, with no line:
    # the Producer was idle when it came.
    assert starts_with_the_turn_before(deciding + 2)
    assert as_read(given_to_the_producer(deciding + 2))[-8:] == [
        ("user", "Make scene 1's picture"),
        PAUSED,
        ("line", ""),
        ("user", "Continue with your work."),
        HOLD,
        ("agent", "Carrying on with scene 1."),
        ("user", "Thanks."),
        HOLD,
    ]


@pytest.mark.usefixtures("messages_wait")
def test_a_message_typed_while_the_producer_writes_its_reply_comes_after_that_reply_for_good(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce",
        meanwhile(lambda: say("It's a mug."), turn(says="What would you like an ad for?")),
        turn(says="A mug: send me its page."),
    )
    say("Hi")
    fake_model.respond("produce", turn(says="I'll read it."))
    say("Here it is.")
    fake_model.respond("produce", turn(says="Reading it now."))
    say("Thanks.")

    assert producer_turns() == 4
    assert as_read(given_to_the_producer(2)) == [
        ("user", "Hi"),
        ("agent", "What would you like an ad for?"),
        ("line", ""),
        ("user", "It's a mug."),
    ]
    # Two turns later the message keeps its place and its line, unchanged; the messages sent
    # while the Producer was idle carry none.
    assert as_read(given_to_the_producer(4)) == [
        ("user", "Hi"),
        ("agent", "What would you like an ad for?"),
        ("line", ""),
        ("user", "It's a mug."),
        ("agent", "A mug: send me its page."),
        ("user", "Here it is."),
        ("agent", "I'll read it."),
        ("user", "Thanks."),
    ]
    assert starts_with_the_turn_before(3)
    assert starts_with_the_turn_before(4)


def test_messages_notes_and_step_results_arriving_mid_turn_never_move_what_came_before(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    first = producer_turns() + 1
    fake_model.respond(
        "produce",
        # A message while the Producer decides to start two scenes: they wait for it.
        meanwhile(
            lambda: send(api, session_id, "Warm light, please."),
            turn(
                calls=[
                    scene_call(1, "Scene 1 opens the ad."),
                    scene_call(2, "Scene 2 shows the mug in use."),
                ]
            ),
        ),
        turn(
            says="Warm light it is.",
            calls=[
                scene_call(1, "Scene 1 opens the ad, in warm light."),
                scene_call(2, "Scene 2 shows the mug in use, in warm light."),
            ],
        ),
        # A scene's picture finishes while it says what it started.
        meanwhile(steps.run_next, turn(says="Both scenes are being drawn.")),
        # The owner pauses while it reads that picture, which cuts that turn.
        meanwhile(lambda: pause(api, session_id), turn(says="Scene 1's picture is ready.")),
    )
    say("Make scenes 1 and 2")
    # Nothing follows the pause until the owner writes.
    fake_model.respond("produce", turn(says="Going on. Scene 2 is still being drawn."))
    say("Go on.")
    last = producer_turns()

    assert last - first >= 3
    for number in range(first + 1, last + 1):
        assert starts_with_the_turn_before(number), number
    shown = as_read(given_to_the_producer(last))
    unseen_by = [
        index for index, each in enumerate(shown) if each == ("tool", "draw_scene_picture")
    ][:2]
    # Every message, note and step result given after the calls of the turn that never saw it.
    assert shown.index(("user", "Warm light, please.")) > max(unseen_by)
    assert shown[shown.index(("user", "Warm light, please.")) - 1] == ("line", "")
    assert shown.index(("agent", "Warm light it is.")) < shown.index(PAUSED)


def test_a_chat_from_before_the_order_rule_opens_and_takes_a_turn_with_every_answer_in_place(
    api: APIClient,
    fake_model: FakeModel,
    checked: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        meanwhile(lambda: say("Make it warm."), turn(says="Which scene first?")),
        turn(says="Warm it is."),
    )
    say("What next?")
    read_before = as_read(given_to_the_producer(producer_turns()))
    # The chat as it was saved before the rule: no message knows when it was given.
    executor = MigrationExecutor(connection)
    try:
        executor.migrate([("chat", "0041_retire_chat_producer_switch")])
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())
    owners_back()
    fake_model.respond("produce", turn(says="Here is the plan."))

    say("Go on.")

    now = given_to_the_producer(producer_turns())
    calls = ToolCall.objects.filter(agent="producer")
    given_calls = {each["call_id"]: each for each in now if each["kind"] == "tool_use"}
    assert set(given_calls) == set(calls.values_list("call_id", flat=True))
    assert all(each["result"] for each in given_calls.values())
    # What it read before keeps its old place, where each message was said, and the message it
    # hasn't read comes last. A chat from before never said which message arrived mid-work,
    # so its messages carry no line.
    *checked_chat, _, _, _, _ = read_before
    assert read_before[-4:] == [
        ("user", "What next?"),
        ("agent", "Which scene first?"),
        ("line", ""),
        ("user", "Make it warm."),
    ]
    assert as_read(now) == [
        *checked_chat,
        ("user", "What next?"),
        ("user", "Make it warm."),
        ("agent", "Which scene first?"),
        ("agent", "Warm it is."),
        ("user", "Go on."),
    ]


def test_a_message_sent_after_the_producer_was_killed_mid_turn_carries_no_line(
    fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    # A chat moved to the direct API (Bedrock was busy) tries Bedrock again once nothing runs.
    Session.objects.filter(pk=session_id).update(claude_on_direct=True)
    fake_model.respond("produce", turn(says="What would you like an ad for?"))
    say("Hi")
    assert not Session.objects.get(pk=session_id).claude_on_direct
    # A later turn's worker was killed as it worked: it gathered, beat a last time and never
    # said it went idle.
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)
    died_at = Session.objects.get(pk=session_id).producer_beat_at
    assert died_at is not None
    Session.objects.filter(pk=session_id).update(
        producer_gathered_at=died_at - timedelta(seconds=1),
        producer_idle_since=died_at - timedelta(seconds=2),
    )
    fake_model.respond("produce", turn(says="Blue it is."))

    say("Make it blue.")

    # Nothing was working when the owner wrote, so the message has no line.
    assert as_read(given_to_the_producer(producer_turns())) == [
        ("user", "Hi"),
        ("agent", "What would you like an ad for?"),
        ("user", "Make it blue."),
    ]


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_reply_written_before_the_rule_keeps_its_place_before_the_call_it_made(
    fake_model: FakeModel, product_page_url: str, session_id: str
) -> None:
    # A worker stopped mid-tool before the rule: the owner's message read, the reply written
    # after it was read, the call it made left without an answer, and nothing stamped.
    session = Session.objects.get(pk=session_id)
    Message.objects.create(session=session, seq=1, role="user", text=product_page_url)
    Session.objects.filter(pk=session_id).update(producer_read_up_to=1)
    Message.objects.create(session=session, seq=2, role="agent", text="Reading it now.")
    ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="read_page",
        call_id="call_left_by_the_stopped_worker",
        arguments={"link": product_page_url, "target_seconds": None},
        read_up_to=1,
    )
    migration = importlib.import_module("chat.migrations.0043_producer_given_order")
    migration.keep_the_places_already_read(apps, None)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("produce", turn(says="The page is read."))

    loop.run(PRODUCER, Session.objects.get(pk=session_id))

    assert as_read(given_to_the_producer(1)) == [
        ("user", product_page_url),
        ("agent", "Reading it now."),
        ("tool", "read_page"),
    ]
