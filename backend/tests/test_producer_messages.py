"""Interrupts: messages the user sends while the producer works, driven through the chat
the way the browser uses it. Only one producer works in a session at a time: an interrupt
is stored straight away, and the producer reads it when its model call returns."""

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import loop
from agents.loop import MID_WORK, SYSTEM_NOTE
from agents.models import ToolCall
from agents.tasks import carry_on_after_the_worker_starts, restart_dead_producers
from chat.models import Session
from gateway.fake import FakeModel, meanwhile, turn

from .conftest import (
    MUG_FRONT,
    READABLE,
    a_producer_last_beat,
    chat,
    given_to_the_producer,
    owners_back,
    producer_turns,
    without_passive_notes,
)

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def what_the_user_said(given: list[dict[str, object]]) -> list[object]:
    """What the user said in a turn's conversation, in order."""
    return [each["text"] for each in given if each["kind"] == "said" and each["by"] == "user"]


@pytest.mark.usefixtures("messages_wait")
def test_an_interrupt_is_taken_and_read_by_the_producer_already_working(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        meanwhile(
            lambda: say("Make it 10 seconds, please."),
            turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        ),
        turn(says="Got it: a 10 second ad."),
    )
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {product_page_url}")

    # One producer: its two turns, and no third from a second producer. The interrupt comes
    # after the call of the turn that never saw it, with the app's line saying so.
    assert producer_turns() == 2
    read_page = ToolCall.objects.get(tool="read_page")
    assert [
        (each["kind"], each.get("text") or each.get("call_id"))
        for each in without_passive_notes(given_to_the_producer(2))
    ] == [
        ("said", f"Make an ad for {product_page_url}"),
        ("tool_use", read_page.call_id),
        ("step_finished", f"{SYSTEM_NOTE} {MID_WORK}"),
        ("said", "Make it 10 seconds, please."),
    ]
    assert chat(api, session_id)[-1] == ("agent", "Got it: a 10 second ad.")


@pytest.mark.usefixtures("messages_wait")
def test_an_interrupt_stops_waiting_when_the_producer_starts_its_next_turn(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    messages_url = f"/api/sessions/{session_id}/messages/"
    polls: list[tuple[list[int], str | None]] = []

    def poll(after: int) -> None:
        response = api.get(messages_url, {"after": after})
        polls.append(
            (
                [message["seq"] for message in response.json()],
                response.headers.get("X-Producer-Read-Up-To"),
            )
        )

    def send_while_the_producer_reads_the_first_message() -> None:
        poll(after=0)
        say("Keep it to ten seconds.")
        poll(after=1)
        poll(after=0)

    fake_model.respond(
        "produce",
        meanwhile(send_while_the_producer_reads_the_first_message, turn()),
        meanwhile(lambda: poll(after=2), turn(says="Ten seconds it is.")),
    )

    say("Make an ad for my mug.")

    assert polls == [([1], "1"), ([2], "1"), ([1, 2], "1"), ([], "2")]
    assert what_the_user_said(given_to_the_producer(2)) == [
        "Make an ad for my mug.",
        "Keep it to ten seconds.",
    ]
    poll(after=0)
    assert polls[-1] == ([1, 2, 3], "2")


def test_a_poll_that_catches_the_reply_also_catches_the_read_mark(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=60)
    say("An ad for my mug.")
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)
    fake_model.respond("produce", turn(says="Send me its page."))
    answered = False

    def answer_as_the_poll_reads_messages(execute: Callable[..., Any], sql: str, *args: Any) -> Any:
        nonlocal answered
        if not answered and sql.startswith("SELECT") and 'FROM "chat_message"' in sql:
            answered = True
            restart_dead_producers()
        return execute(sql, *args)

    with connection.execute_wrapper(answer_as_the_poll_reads_messages):
        response = api.get(f"/api/sessions/{session_id}/messages/")

    assert [message["text"] for message in response.json()] == [
        "An ad for my mug.",
        "Send me its page.",
    ]
    assert response.headers.get("X-Producer-Read-Up-To") == "1"


def test_a_legacy_reply_marks_its_photo_message_read_and_leaves_a_repeat_waiting(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="What does it look like?"), turn(says="I see the mug."))
    say("An ad for my mug.")
    say("Try this.", ("front.png", MUG_FRONT))
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=60)
    say("Try this.", ("front.png", MUG_FRONT))
    executor = MigrationExecutor(connection)
    try:
        executor.migrate([("chat", "0025_merge_0024_ad_style_choice_0024_plan_card")])
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())
    owners_back()

    response = api.get(f"/api/sessions/{session_id}/messages/")

    assert [message["seq"] for message in response.json() if message["text"] == "Try this."] == [
        3,
        5,
    ]
    assert response.headers.get("X-Producer-Read-Up-To") == "3"


def test_once_the_producer_has_replied_the_next_message_starts_it_again(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="What would you like an ad for?"))
    say("Hi")
    assert not Session.objects.get(pk=session_id).producer_running
    fake_model.respond("produce", turn(says="A mug: send me its page."))

    say("A mug")

    assert producer_turns() == 2
    assert chat(api, session_id)[-1] == ("agent", "A mug: send me its page.")


@pytest.mark.usefixtures("messages_wait")
def test_an_interrupt_sent_while_the_producer_writes_its_reply_is_answered_before_it_stops(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce",
        meanwhile(lambda: say("It's a mug."), turn(says="What would you like an ad for?")),
        turn(says="A mug: send me its page."),
    )

    say("Hi")

    assert producer_turns() == 2
    assert what_the_user_said(given_to_the_producer(2)) == ["Hi", "It's a mug."]
    assert chat(api, session_id)[-2:] == [
        ("agent", "What would you like an ad for?"),
        ("agent", "A mug: send me its page."),
    ]


def test_two_interrupts_sent_during_one_turn_are_both_given_to_the_next_in_order(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    def the_user_sends_two_messages() -> None:
        say("Make it 10 seconds.")
        say("And cheerful, please.")

    fake_model.respond(
        "produce",
        meanwhile(
            the_user_sends_two_messages,
            turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        ),
        turn(says="A cheerful 10 second ad, coming up."),
    )
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {product_page_url}")

    assert producer_turns() == 2
    assert what_the_user_said(given_to_the_producer(2)) == [
        f"Make an ad for {product_page_url}",
        "Make it 10 seconds.",
        "And cheerful, please.",
    ]


def test_when_the_producer_has_to_stop_the_next_message_tries_again(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", RuntimeError("the model fell over"))
    say("Hi")
    assert chat(api, session_id)[-1] == ("notice", loop.STOPPED)
    assert not Session.objects.get(pk=session_id).producer_running
    fake_model.respond("produce", turn(says="What would you like an ad for?"))

    say("Hello again")

    assert chat(api, session_id)[-1] == ("agent", "What would you like an ad for?")


def test_a_dead_producer_is_started_again_with_what_was_sent_meanwhile(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=60)
    say("Make me an ad for my mug")
    assert producer_turns() == 0  # The producer working in the session will read it.
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)
    fake_model.respond("produce", turn(says="Happy to: what's the link to your mug?"))

    restart_dead_producers()

    assert what_the_user_said(given_to_the_producer(1)) == ["Make me an ad for my mug"]
    assert chat(api, session_id)[-1] == ("agent", "Happy to: what's the link to your mug?")


def test_a_producer_that_beat_recently_is_left_to_work(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=10)
    # What a second producer would say, were one wrongly started.
    fake_model.respond("produce", turn(says="What would you like an ad for?"))

    restart_dead_producers()

    assert producer_turns() == 0
    assert chat(api, session_id) == []


def test_a_producer_working_when_the_worker_stopped_is_started_again_as_the_worker_starts(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=60)
    say("Make me an ad for my mug")
    fake_model.respond("produce", turn(says="Happy to: what's the link to your mug?"))

    # There is one worker, so as it starts no producer from before can still be working,
    # however recently it beat.
    carry_on_after_the_worker_starts()

    assert what_the_user_said(given_to_the_producer(1)) == ["Make me an ad for my mug"]
    assert chat(api, session_id)[-1] == ("agent", "Happy to: what's the link to your mug?")


def test_a_photo_the_user_sends_with_no_words_is_given_to_the_producer_as_a_note(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="Nice mug! What's the link to its page?"))

    say("", ("front.png", MUG_FRONT))

    assert what_the_user_said(given_to_the_producer(1)) == [
        "[Attached 1 picture: owner photo 1 (chat picture 1)]"
    ]


def test_the_shop_owners_photos_are_numbered_through_the_chat_for_the_producer(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    # The producer can't see them, so a fix names each one by its number (owner photos).
    fake_model.respond("produce", turn(says="Nice mug!"), turn(says="And those?"))

    say("", ("front.png", MUG_FRONT))
    say("These two too", ("side.png", MUG_FRONT), ("back.png", MUG_FRONT))

    assert what_the_user_said(given_to_the_producer(2)) == [
        "[Attached 1 picture: owner photo 1 (chat picture 1)]",
        "These two too\n\n[Attached 2 pictures: owner photos 2 and 3 (chat pictures 2 and 3)]",
    ]


def test_a_message_sent_to_a_dead_producer_starts_it_again(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)
    fake_model.respond("produce", turn(says="Happy to: what's the link to your mug?"))

    say("Make me an ad for my mug")

    assert chat(api, session_id)[-1] == ("agent", "Happy to: what's the link to your mug?")


HEARTBEAT_SECONDS = 0.05


def beat_after[Beat](seen: Beat, last_beat: Callable[[], Beat]) -> Beat:
    """The next `last_beat` after `seen`, waited for up to forty heartbeats; `seen` again if
    nothing beats. Shared with test_producer_scenes.py, whose steps beat the same way."""
    waited_until = time.monotonic() + 40 * HEARTBEAT_SECONDS
    while (now := last_beat()) == seen and time.monotonic() < waited_until:
        time.sleep(HEARTBEAT_SECONDS / 5)
    return now


def test_the_producer_beats_while_it_works_and_stops_beating_when_it_ends(
    fake_model: FakeModel, session_id: str, say: Callable[..., None], settings: Settings
) -> None:
    settings.PRODUCER_HEARTBEAT_SECONDS = HEARTBEAT_SECONDS

    def last_beat() -> datetime | None:
        return Session.objects.get(pk=session_id).producer_seen_at

    beats: list[datetime | None] = []

    def the_producer_thinks_for_a_while() -> None:
        beats.append(last_beat())
        beats.append(beat_after(beats[0], last_beat))

    fake_model.respond("produce", meanwhile(the_producer_thinks_for_a_while, turn(says="Hello!")))

    say("Hi")
    ended = last_beat()

    assert beats[0] is not None and beats[1] is not None
    assert beats[1] > beats[0]
    # It stops beating once it has replied: three heartbeats later, none has landed.
    waited_until = time.monotonic() + 3 * HEARTBEAT_SECONDS
    while time.monotonic() < waited_until:
        assert last_beat() == ended
        time.sleep(HEARTBEAT_SECONDS / 5)
