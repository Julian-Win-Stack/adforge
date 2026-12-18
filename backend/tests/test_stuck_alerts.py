"""Stuck alerts (spec #1830): staff's emails when a shop gets stuck. Direct calls of the minute
task with rows made in the database and Django's test mailbox; no chat around them."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from pytest_django import Settings

from accounts.auth import MACHINE_USERNAME
from activity import stuck_alerts, tasks
from activity.models import Mailed
from chat import messages
from chat.models import Message, Session
from jobs import notices
from jobs.models import Job, PlanCard, ProducedItem, Product, ProductPhoto

pytestmark = pytest.mark.django_db

# 9:00 AM UTC = 1:00 AM Pacific.
START = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
IDEA = {"idea": {"title": "The first sip"}}


@pytest.fixture(autouse=True)
def staff_inbox(settings: Settings) -> None:
    settings.PUBLIC_APP_URL = "https://app.example.com"
    settings.STUCK_ALERTS = True
    User.objects.create_user(username="owner@example.com", email="owner@example.com", is_staff=True)


def at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


def run(minutes: float) -> list[mail.EmailMessage]:
    """Runs the minute task at `minutes`; the emails it sent."""
    before = len(mail.outbox)
    tasks.mail_staff_when_shops_get_stuck(now=at(minutes))
    return list(mail.outbox[before:])


def shipped() -> None:
    """The first run, before any of the test's chats."""
    assert run(-1000) == []


def subjects(sent: list[mail.EmailMessage]) -> list[str]:
    return [str(one.subject) for one in sent]


def shop(email: str = "shop@example.com", **more: Any) -> User:
    return User.objects.create_user(username=email, email=email, **more)


def chat(owner: User | None = None, name: str = "Mug") -> Session:
    session = Session.objects.create(owner=owner or shop(), name=name)
    Session.objects.filter(pk=session.pk).update(created_at=at(-30))
    Product.objects.create(session=session, product_url="https://shop.example.com/mug")
    return session


def say(session: Session, role: str, text: str, minutes: float, **more: Any) -> Message:
    message = messages.add(session, role=role, text=text, **more)
    Message.objects.filter(pk=message.pk).update(created_at=at(minutes))
    message.refresh_from_db()
    return message


def warn(session: Session, kind: notices.Kind, text: str, minutes: float) -> None:
    product = Product.objects.get(session=session)
    product.warnings.append(
        {"kind": kind.name, "text": text, "at": at(minutes).isoformat(), "level": "problem"}
    )
    product.save(update_fields=["warnings"])


def stopped(session: Session, minutes: float, why: str = "Claude answered 500") -> None:
    """What agents/loop.py:say_it_stopped leaves: the developer reason and the stop line."""
    warn(session, notices.PRODUCER_GAVE_UP, why, minutes)
    warn(session, notices.PRODUCER_STOPPED, "I had to stop for a moment.", minutes)
    say(session, Message.Role.NOTICE, "I had to stop for a moment.", minutes)


# The shared sender and A1: the agent stopped.


def test_a_stop_mails_once_after_5_minutes_with_the_line_the_reason_and_links() -> None:
    shipped()
    session = chat()
    say(session, Message.Role.USER, "https://shop.example.com/mug", 0)
    say(session, Message.Role.AGENT, "Reading your page.", 1)
    stopped(session, 2, why="an unexpected error happened: boom")

    assert run(6) == []
    sent = run(7)

    assert subjects(sent) == ["Stuck: shop@example.com, the agent stopped"]
    assert sent[0].to == ["owner@example.com"]
    body = sent[0].body
    assert "The agent stopped at Dec 16, 1:02 AM PT" in body
    assert "The shop saw: I had to stop for a moment." in body
    assert "Why (for us): an unexpected error happened: boom" in body
    assert "The agent last said (Dec 16, 1:01 AM PT): Reading your page." in body
    assert f"https://app.example.com/chats/{session.pk}" in body
    assert f"https://app.example.com/activity/{session.owner_id}" in body
    assert run(8) == []


def test_stops_without_the_agent_writing_between_are_one_incident() -> None:
    shipped()
    session = chat()
    say(session, Message.Role.USER, "make it", 0)
    stopped(session, 1)
    assert len(run(7)) == 1
    say(session, Message.Role.USER, "continue", 8)
    stopped(session, 9)
    assert run(20) == []

    say(session, Message.Role.AGENT, "Back at it.", 21)
    stopped(session, 22)
    assert len(run(28)) == 1


def test_no_stop_mail_when_the_agent_wrote_after_or_it_runs_again() -> None:
    shipped()
    answered = chat()
    stopped(answered, 0)
    say(answered, Message.Role.AGENT, "Back at it.", 3)
    running = chat(shop("two@example.com"))
    stopped(running, 0)
    Session.objects.filter(pk=running.pk).update(producer_running=True)

    assert run(10) == []


def test_staff_machine_and_deleted_chats_are_left_out() -> None:
    shipped()
    for owner in (
        User.objects.get(username="owner@example.com"),
        shop(MACHINE_USERNAME),
    ):
        stopped(chat(owner), 0)
    deleted = chat(shop("gone@example.com"))
    stopped(deleted, 0)
    Session.objects.filter(pk=deleted.pk).update(deleted_at=at(1))

    assert run(10) == []


def test_switched_off_claims_without_sending(settings: Settings) -> None:
    shipped()
    session = chat()
    stopped(session, 0)
    settings.STUCK_ALERTS = False

    assert run(10) == []
    assert Mailed.objects.get(kind=stuck_alerts.STOPPED).sent is False
    settings.STUCK_ALERTS = True
    assert run(11) == []


def test_at_most_20_a_pacific_day_and_the_21st_is_logged_never_sent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    shipped()
    for number in range(21):
        stopped(chat(shop(f"shop{number}@example.com")), 0)

    with caplog.at_level(logging.ERROR, logger="activity.stuck_alerts"):
        sent = run(10)

    assert len(sent) == 20
    assert "stuck alerts went already" in caplog.text
    assert Mailed.objects.filter(kind=stuck_alerts.STOPPED, sent=False).count() == 1
    assert run(11) == []


def test_the_cap_starts_again_at_pacific_midnight() -> None:
    # 7:30 AM UTC is 11:30 PM Pacific the evening before; 8:30 AM UTC is past midnight.
    late = datetime(2026, 12, 16, 7, 30, tzinfo=UTC)
    for number in range(20):
        stuck_alerts.send(None, stuck_alerts.MAIL, str(number), subject="s", lines=[], now=late)
    assert stuck_alerts.sent_today(late) == 20

    after = late + timedelta(hours=1)
    assert stuck_alerts.send(None, stuck_alerts.MAIL, "next", subject="s", lines=[], now=after)


def test_first_run_claims_what_is_due_and_old_incidents_are_never_mailed() -> None:
    session = chat()
    stopped(session, 0)
    assert run(10) == []  # The first run.
    assert Mailed.objects.get(kind=stuck_alerts.STOPPED).sent is False

    old = chat(shop("old@example.com"))
    stopped(old, -25 * 60)
    say(old, Message.Role.USER, "hello?", 5)  # Keeps the chat among the recent ones.
    sent = run(11)
    assert all("old@example.com" not in one.subject for one in sent)


def test_pacific_time_words() -> None:
    assert stuck_alerts.pacific(datetime(2026, 12, 18, 8, 19, tzinfo=UTC)) == "Dec 18, 12:19 AM PT"
    assert stuck_alerts.pacific(datetime(2026, 7, 1, 20, 5, tzinfo=UTC)) == "Jul 1, 1:05 PM PT"


# A2: no answer.


def test_an_unanswered_message_mails_after_10_minutes_once() -> None:
    shipped()
    session = chat()
    say(session, Message.Role.AGENT, "Here are the ideas.", 0)
    say(session, Message.Role.USER, "Make the second one", 1)
    Session.objects.filter(pk=session.pk).update(producer_running=True, producer_beat_at=at(10))

    assert run(10) == []
    sent = run(11)

    assert subjects(sent) == ["Stuck: shop@example.com, no answer for 10 minutes"]
    body = sent[0].body
    assert "The shop sent a message at Dec 16, 1:01 AM PT" in body
    assert "They sent: Make the second one" in body
    assert "The agent is marked running; its heartbeat last beat at Dec 16, 1:10 AM PT." in body
    assert run(12) == []

    say(session, Message.Role.AGENT, "On it.", 13)
    say(session, Message.Role.USER, "and the third", 14)
    assert subjects(run(25)) == ["Stuck: shop@example.com, no answer for 10 minutes"]


def test_no_answer_mail_when_answered_by_a_card_paused_or_stopped() -> None:
    shipped()
    carded = chat()
    say(carded, Message.Role.USER, "hi", 0)
    card = PlanCard.objects.create(session=carded, card={})
    PlanCard.objects.filter(pk=card.pk).update(created_at=at(3))
    paused = chat(shop("paused@example.com"))
    say(paused, Message.Role.USER, "hi", 0)
    Session.objects.filter(pk=paused.pk).update(paused_at=at(1))
    halted = chat(shop("halted@example.com"))
    say(halted, Message.Role.USER, "hi", 0)
    stopped(halted, 1)

    assert subjects(run(12)) == ["Stuck: halted@example.com, the agent stopped"]


def test_a_pasted_page_is_not_a_message_waiting_for_an_answer() -> None:
    shipped()
    session = chat()
    say(session, Message.Role.AGENT, "Paste your page.", 0)
    say(session, Message.Role.USER, "the page text", 1, pasted_page=True)

    assert run(15) == []


# A3: picked ads very late.


def picked(session: Session, minutes: float, count: int = 1) -> list[Job]:
    product = Product.objects.get(session=session)
    first = Job.objects.filter(session=session).count() + 1
    return [
        Job.objects.create(
            session=session, number=number, product=product, chosen_plan=IDEA,
            picked_at=at(minutes),
        )
        for number in range(first, first + count)
    ]


def finished(job: Job, minutes: float) -> None:
    made = ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.FINISHED_AD)
    ProducedItem.objects.filter(pk=made.pk).update(created_at=at(minutes))


@pytest.mark.parametrize(("ads", "due"), [(1, 35), (2, 45), (3, 45), (4, 55)])
def test_picked_ads_mail_15_minutes_past_the_told_top(ads: int, due: int) -> None:
    shipped()
    session = chat()
    say(session, Message.Role.USER, "make them", 0)
    say(session, Message.Role.AGENT, "Making them.", 0.5)
    picked(session, 0, count=ads)

    assert run(due - 1) == []
    sent = run(due)
    assert subjects(sent) == ["Stuck: shop@example.com, ads late"]
    assert "picked at Dec 16, 1:00 AM PT" in sent[0].body
    assert "Stage: writing." in sent[0].body
    assert run(due + 30) == []


def test_late_ads_left_out_when_paused_on_hold_stopped_asking_or_finished() -> None:
    shipped()
    sessions = [chat(shop(f"shop{n}@example.com")) for n in range(5)]
    for session in sessions:
        say(session, Message.Role.USER, "make it", 0)
        say(session, Message.Role.AGENT, "Making it.", 0.5)
    for session in sessions:
        picked(session, 0)
    Session.objects.filter(pk=sessions[0].pk).update(paused_at=at(1))
    Session.objects.filter(pk=sessions[1].pk).update(on_hold_since=at(1))
    stopped(sessions[2], 34)
    PlanCard.objects.create(session=sessions[3], card={})  # An open card asks the owner.
    finished(sessions[4].jobs.get(), 20)

    assert run(36) == []


# A5: page or product photo not fixed.


def test_the_page_panel_still_wanted_after_10_minutes_mails_once() -> None:
    shipped()
    session = chat()
    say(
        session, Message.Role.NOTICE, "I couldn't read your page. Paste it here.", 0,
        wants_pasted_page=True,
    )

    assert run(9) == []
    sent = run(10)
    assert subjects(sent) == ["Stuck: shop@example.com, page couldn't be read"]
    assert "The shop saw: I couldn't read your page. Paste it here." in sent[0].body
    assert run(11) == []


def test_the_page_panel_settled_in_time_sends_nothing() -> None:
    shipped()
    session = chat()
    say(session, Message.Role.NOTICE, "Paste it here.", 0, wants_pasted_page=True)
    say(session, Message.Role.NOTICE, "Thanks, I have it.", 5, wants_pasted_page=False)

    assert run(15) == []


def test_a_read_page_without_a_product_photo_mails_after_10_minutes() -> None:
    shipped()
    session = chat()
    say(session, Message.Role.USER, "https://shop.example.com/mug", 0)
    say(session, Message.Role.AGENT, "Reading it.", 1)
    Product.objects.filter(session=session).update(page_text="A mug.")
    warn(session, notices.NO_PRODUCT_PHOTO, "I couldn't find a photo of your product.", 2)

    assert run(11) == []
    assert subjects(run(12)) == ["Stuck: shop@example.com, no product photo"]

    fixed = chat(shop("fixed@example.com"))
    say(fixed, Message.Role.USER, "https://shop.example.com/mug", 0)
    say(fixed, Message.Role.AGENT, "Reading it.", 1)
    Product.objects.filter(session=fixed).update(page_text="A mug.")
    ProductPhoto.objects.create(product=fixed.product, source_url="https://x/1.jpg", position=1)
    assert run(30) == []
