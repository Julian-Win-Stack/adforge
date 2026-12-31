"""Emails to staff about shops (spec #1766 "Emails to staff", ticket #1771): signed up, first
ad finished. Direct calls of what the minute task runs, with rows made in the database and
Django's test mailbox."""

from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth.models import User
from django.core import mail
from pytest_django import Settings

from activity import staff_mail
from chat import messages
from chat.models import Attachment, Message, Session
from jobs.models import Job, ProducedItem, Product

pytestmark = pytest.mark.django_db

START = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def staff_inbox(settings: Settings) -> None:
    settings.PUBLIC_APP_URL = "https://app.example.com"
    settings.ACTIVITY_ALERTS = True
    User.objects.create_user(username="owner@example.com", email="owner@example.com", is_staff=True)


def at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


def run(minutes: float) -> list[mail.EmailMessage]:
    """Runs the task at `minutes`; the emails it sent."""
    before = len(mail.outbox)
    staff_mail.send_due(now=at(minutes))
    return list(mail.outbox[before:])


def shipped() -> None:
    """The first run, before any of the test's shops exist."""
    assert run(-1000) == []


def shop(email: str = "shop@example.com", joined: float = 0) -> User:
    return User.objects.create_user(username=email, email=email, date_joined=at(joined))


def test_signed_up_goes_once_with_where_it_stands_and_the_activity_link() -> None:
    shipped()
    ring = shop()

    sent = run(1)

    assert [one.subject for one in sent] == ["New shop signed up: shop@example.com"]
    assert sent[0].to == ["owner@example.com"]
    body = sent[0].body
    assert "shop@example.com signed up at Dec 16, 1:00 AM PT." in body
    assert "Where it stands: no ad made · got as far as signing up · no card." in body
    assert f"https://app.example.com/activity/{ring.pk}" in body
    assert run(2) == []


def chat(owner: User, name: str = "Double Knot Ring") -> Session:
    return Session.objects.create(owner=owner, name=name)


def said(session: Session, minutes: float) -> None:
    sent = messages.add(session, role=Message.Role.USER, text="https://shop.example.com/ring")
    Message.objects.filter(pk=sent.pk).update(created_at=at(minutes))


def finished(session: Session, shown: float, number: int = 1) -> None:
    """Ad `number` of the chat finished and shown at `shown`."""
    product, _ = Product.objects.get_or_create(
        session=session, defaults={"product_url": "https://shop.example.com/ring"}
    )
    job = Job.objects.create(session=session, number=number, product=product)
    file = f"ads/{session.pk}/ad{number}.mp4"
    ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.FINISHED_AD, file=file)
    shown_in = messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, file)],
    )
    Message.objects.filter(pk=shown_in.pk).update(created_at=at(shown))


def subjects(sent: list[mail.EmailMessage]) -> list[str]:
    return [str(one.subject) for one in sent]


def test_first_ad_finished_goes_once_with_the_chat_link_and_where_it_stands() -> None:
    shipped()
    ring = shop()
    run(1)
    session = chat(ring)
    said(session, 2)
    finished(session, 14)

    sent = run(15)

    assert subjects(sent) == ["First ad finished: shop@example.com"]
    body = sent[0].body
    assert (
        "shop@example.com's first ad was finished and shown in their chat at Dec 16, 1:14 AM PT."
        in body
    )
    assert "Where it stands: 1 ad made · got as far as having its ad finished · no card." in body
    assert "First message" not in body
    assert f"https://app.example.com/activity/{ring.pk}" in body
    assert f"https://app.example.com/chats/{session.pk}" in body
    finished(session, 30, number=2)
    assert run(31) == []


def test_the_first_run_mails_nothing_for_what_is_already_past() -> None:
    ring = shop()
    session = chat(ring)
    finished(session, 14)

    assert run(71) == []
    assert run(72) == []

    shop("new@example.com", joined=127)
    assert subjects(run(128)) == ["New shop signed up: new@example.com"]


def test_staff_and_the_machine_account_never_trigger_an_email() -> None:
    shipped()
    for name in ("helper@example.com", "machine"):
        user = User.objects.create_user(
            username=name, email=name, is_staff=name != "machine", date_joined=at(0)
        )
        finished(chat(user), 5)

    assert run(62) == []


def test_alerts_off_send_nothing_and_leave_nothing_to_send_later(settings: Settings) -> None:
    shipped()
    settings.ACTIVITY_ALERTS = False
    ring = shop()
    finished(chat(ring), 5)

    assert run(6) == []
    settings.ACTIVITY_ALERTS = True
    assert run(7) == []
