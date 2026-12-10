"""Chats at once (ticket #1561): a limited account may have at most CHATS_AT_ONCE chats working
at the same time. An owner action that would start a third is refused and saves nothing; a
chat already working, staff, and a box with the limit off are never refused. Through the chat,
with the Producer scripted and model services faked."""

import threading
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from chat.models import Message, Session
from gateway.fake import turn

from .conftest import ScriptedProducer, shop_owner, signed_in_client
from .test_chat_api import _running_step
from .test_plan_card import _answer, _card_shown, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read", "only_this_rule"),
]

REFUSED = (
    "Two of your chats are making ads right now. This one can start when one of them finishes."
)


@pytest.fixture
def only_this_rule(settings: Settings) -> None:
    """The live box runs with the machine-wide one-at-a-time rule off."""
    settings.ONE_AD_AT_A_TIME = False


@pytest.fixture
def limit_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(minutes=1)).isoformat()


@pytest.fixture
def staff() -> User:
    return User.objects.create_user(
        "julian@adforge.test", "julian@adforge.test", "pw", is_staff=True
    )


def _chat(owner: User | None = None, *, working: bool = False) -> str:
    chat = Session.objects.create(owner=owner or shop_owner(), producer_running=working)
    return str(chat.pk)


def _two_working(owner: User | None = None) -> list[str]:
    return [_chat(owner, working=True), _chat(owner, working=True)]


def _send(api: APIClient, session_id: str, text: str) -> Any:
    return api.post(f"/api/sessions/{session_id}/messages/", {"text": text}, format="multipart")


def _refused(response: Any) -> None:
    assert response.status_code == 409, response.content
    assert response.json() == {"detail": REFUSED, "code": "chats_at_once"}


def _stop(session_id: str) -> None:
    Session.objects.filter(pk=session_id).update(producer_running=False)


ACTIONS: dict[str, Callable[[APIClient, str, int], Any]] = {
    "message": lambda api, chat, _: _send(api, chat, "Make the music louder."),
    "send now": lambda api, chat, _: api.post(f"/api/sessions/{chat}/messages/1/send-now/"),
    "answer the Ideas card": lambda api, chat, card: _answer(api, chat, card, ideas=[0]),
    "change the Ideas card": lambda api, chat, card: api.post(
        f"/api/sessions/{chat}/plan-cards/{card}/changes/",
        {"notes": {"0": "Make it shorter."}},
        format="json",
    ),
    "use a version": lambda api, chat, _: api.post(
        f"/api/sessions/{chat}/scenes/1/use/?ad=1", {"version": 2}, format="json"
    ),
}


@pytest.mark.parametrize("action", list(ACTIONS))
@pytest.mark.usefixtures("limit_on")
def test_each_owner_action_in_a_third_chat_is_refused_and_saves_nothing(
    action: str,
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url)
    card = _the_card(api, session_id)["id"]
    _two_working()
    messages_before = Message.objects.filter(session_id=session_id).count()

    _refused(ACTIONS[action](api, session_id, card))

    assert Message.objects.filter(session_id=session_id).count() == messages_before
    assert _the_card(api, session_id)["state"] == "open"
    assert not Session.objects.get(pk=session_id).producer_running


@pytest.mark.usefixtures("limit_on")
def test_the_third_chat_starts_once_one_of_the_two_finishes(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    first, _ = _two_working()
    _refused(_send(api, session_id, "Make it brighter."))

    _stop(first)
    producer.fake_model.respond("produce", turn(says="Brighter."))

    assert _send(api, session_id, "Make it brighter.").status_code == 201
    assert "Brighter." in producer.said()


@pytest.mark.usefixtures("limit_on")
def test_a_working_chat_takes_its_owners_messages_while_two_others_work(
    api: APIClient, session_id: str
) -> None:
    _two_working()
    Session.objects.filter(pk=session_id).update(
        producer_running=True, producer_seen_at=timezone.now()
    )

    assert _send(api, session_id, "Also make it brighter.").status_code == 201


@pytest.mark.usefixtures("limit_on")
def test_waiting_deleted_and_dead_chats_do_not_count(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    # Waiting for its owner's answer on an Ideas card: not working.
    _card_shown(producer, product_page_url)
    _chat(working=True)
    deleted = _chat(working=True)
    Session.objects.filter(pk=deleted).update(deleted_at=timezone.now())
    crashed = _chat()
    # A step still marked running whose worker went silent too long ago.
    _running_step(crashed, seen_ago=timedelta(seconds=121))
    fresh = _chat()
    producer.fake_model.respond("produce", turn(says="Third chat working."))

    assert _send(api, fresh, "Make an ad for my mug").status_code == 201

    # A step heard from recently does count.
    _running_step(_chat(), seen_ago=timedelta(seconds=30))
    _refused(_send(api, _chat(), "Make an ad for my mug"))


@pytest.mark.usefixtures("limit_on")
def test_staff_are_never_held_to_it(producer: ScriptedProducer, staff: User) -> None:
    staff_api = signed_in_client(staff)
    _two_working(staff)
    _two_working()

    for chat in (_chat(staff), _chat()):
        producer.fake_model.respond("produce", turn(says="Read."))
        response = _send(staff_api, chat, "A note from staff.")
        assert response.status_code == 201, response.content


def test_with_the_limit_off_nobody_is_held_to_it(api: APIClient) -> None:
    _two_working()

    assert _send(api, _chat(), "Make an ad for my mug").status_code == 201


@pytest.mark.usefixtures("limit_on")
def test_two_messages_at_the_same_moment_start_only_one_chat(
    producer: ScriptedProducer, api: APIClient
) -> None:
    _chat(working=True)
    idle = [_chat(), _chat()]
    let_go = threading.Event()

    def slow_turn(_: Any) -> Any:
        # The first chat to start keeps working until the other message has been answered.
        let_go.wait(timeout=30)
        return turn(says="Working on it.")

    producer.fake_model.answer_unscripted("produce", slow_turn)
    barrier = threading.Barrier(2)
    answers: dict[str, int] = {}

    def send(chat: str) -> None:
        try:
            barrier.wait()
            answers[chat] = _send(signed_in_client(), chat, "Make an ad for my mug").status_code
            if answers[chat] == 409:
                let_go.set()
        finally:
            connection.close()

    threads = [threading.Thread(target=send, args=(chat,)) for chat in idle]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    let_go.set()

    assert sorted(answers.values()) == [201, 409]
