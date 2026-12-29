"""Staff's Chats tab (activity/shop_chats.py), and who wrote a message in a shop's chat."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext

from activity import shop_chats
from chat import messages, waiting_messages
from chat.models import Message, Session

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

START = datetime(2026, 12, 29, 20, 0, tzinfo=UTC)


@pytest.fixture
def julian() -> User:
    return User.objects.create_user("julian@example.com", "julian@example.com", is_staff=True)


@pytest.fixture
def shop() -> User:
    return User.objects.create_user("hello@pearls.example")


def chat(owner: User, name: str, started: float) -> Session:
    session = Session.objects.create(owner=owner, name=name)
    Session.objects.filter(pk=session.pk).update(created_at=START + timedelta(minutes=started))
    return session


def wrote(session: Session, minutes: float, text: str, by: User | None = None) -> Message:
    message = messages.add(session, role=Message.Role.USER, text=text, sent_by=by)
    Message.objects.filter(pk=message.pk).update(created_at=START + timedelta(minutes=minutes))
    return message


def test_shops_chats_are_listed_by_the_shops_newest_message(julian: User, shop: User) -> None:
    jeans, dress, quiet = chat(shop, "Jeans", 0), chat(shop, "Dress", 1), chat(shop, "Quiet", 15)
    wrote(chat(julian, "Staff's own", 2), 50, "mine")
    wrote(dress, 10, "video")
    wrote(jeans, 5, "hi", by=shop)
    wrote(jeans, 20, "from before it was kept")
    wrote(jeans, 40, "I fixed it", by=julian)
    messages.add(jeans, role=Message.Role.AGENT, text="ok")
    Session.objects.filter(pk=dress.pk).update(deleted_at=START)
    with CaptureQueriesContext(
        connection,
    ) as few:
        listed = shop_chats.every_chat()
    assert [(one["chat"]["name"], one["sent"], one["last_at"]) for one in listed] == [
        ("Jeans", 2, START + timedelta(minutes=20)),
        ("Quiet", 0, None),
        ("Dress", 1, START + timedelta(minutes=10)),
    ]
    assert [one["chat"]["hidden"] for one in listed] == [False, False, True]
    assert quiet.pk == uuid.UUID(listed[1]["chat"]["id"])
    chat(User.objects.create_user("info@libas.example"), "Another", 3)
    with CaptureQueriesContext(connection) as more:
        shop_chats.every_chat()
    assert len(more) == len(few)


def test_a_chat_lists_what_the_shop_wrote_also_what_it_removed(julian: User, shop: User) -> None:
    session = chat(shop, "Jeans", 0)
    wrote(session, 1, "video")
    waiting_messages.withdraw(wrote(session, 2, "oops"), session)
    wrote(session, 3, "I fixed it", by=julian)
    found = shop_chats.one_chat(session.pk)
    assert found is not None
    assert [(one["what"], one["text"], one["by_staff"]) for one in found] == [
        ("Sent a message", "video", False),
        ("Sent, then removed", None, False),
        ("Sent a message, written by julian@example.com", "I fixed it", True),
    ]
    assert found[0]["at"] == START + timedelta(minutes=1)
    assert shop_chats.one_chat(chat(julian, "Staff's own", 1).pk) is None


def test_an_account_marked_as_staffs_own_is_told_apart_until_it_is_not(
    julian: User, shop: User
) -> None:
    session = chat(shop, "Jeans", 0)
    address = f"/api/activity/accounts/{shop.pk}/own/"
    staff = signed_in_client(julian)
    for own in (True, False):
        assert staff.post(address, {"own": own}, format="json").status_code == 204
        assert [one["own"] for one in shop_chats.every_chat()] == [own]
    theirs = signed_in_client(shop)
    assert theirs.post(address, {"own": True}, format="json").status_code == 403
    assert theirs.get("/api/activity/chats/").status_code == 403
    assert theirs.get(f"/api/activity/chats/{session.pk}/").status_code == 403


def test_only_staff_are_told_that_staff_wrote_in_a_shops_chat(julian: User, shop: User) -> None:
    session = chat(shop, "Jeans", 0)
    wrote(session, 1, "video", by=shop)
    wrote(session, 2, "I fixed it", by=julian)
    own = chat(julian, "Staff's own", 0)
    wrote(own, 1, "mine", by=julian)

    def said_by(who: User, one: Session) -> list[str | None]:
        found = signed_in_client(who).get(f"/api/sessions/{one.pk}/messages/", {"after": 0})
        return [message.get("written_by") for message in found.json()]

    assert said_by(julian, session) == [None, "julian@example.com"]
    assert said_by(shop, session) == [None, None]
    assert said_by(julian, own) == [None]
