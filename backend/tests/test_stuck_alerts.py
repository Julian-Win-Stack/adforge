"""Stuck alerts (spec #1830): staff's emails when a shop gets stuck. Direct calls of the minute
task with rows made in the database and Django's test mailbox; no chat around them."""

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.db.models import Value
from django.db.models.functions import Concat
from django.test import Client
from django.utils import timezone
from pytest_django import Settings

from accounts import emails
from accounts.auth import MACHINE_USERNAME
from accounts.models import AdAllowance, MoreAdsAsk
from activity import health, stuck_alerts, tasks
from activity.models import Mailed, Row
from agents import loop
from agents import tasks as agent_tasks
from chat import messages
from chat.models import Message, Session
from gateway import gateway
from gateway.anthropic_adapter import AnthropicProvider
from gateway.types import (
    AZURE_TEXT,
    BEDROCK_TEXT,
    ModelRequestFailed,
    RefusedForMoney,
    Said,
    TurnHandoff,
    TurnRequest,
)
from jobs import firecrawl, notices
from jobs.models import Job, PlanCard, ProducedItem, Product, ProductPhoto

pytestmark = [pytest.mark.usefixtures("three_free_ads"), pytest.mark.django_db]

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


def say(session: Session, role: Message.Role, text: str, minutes: float, **more: Any) -> Message:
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
            session=session,
            number=number,
            product=product,
            chosen_plan=IDEA,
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
        session,
        Message.Role.NOTICE,
        "I couldn't read your page. Paste it here.",
        0,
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

    pasted = chat(shop("pasted@example.com"))
    say(pasted, Message.Role.USER, "the page", 20, pasted_page=True)
    say(pasted, Message.Role.AGENT, "Thanks.", 20)
    Product.objects.filter(session=pasted).update(page_text="A mug.")
    warn(pasted, notices.PASTE_WANTS_PHOTOS, "Attach a photo of your product.", 20)
    assert run(29) == []
    assert subjects(run(30)) == ["Stuck: pasted@example.com, no product photo"]

    fixed = chat(shop("fixed@example.com"))
    say(fixed, Message.Role.USER, "https://shop.example.com/mug", 0)
    say(fixed, Message.Role.AGENT, "Reading it.", 1)
    Product.objects.filter(session=fixed).update(page_text="A mug.")
    ProductPhoto.objects.create(product=fixed.product, source_url="https://x/1.jpg", position=1)
    assert run(30) == []


# A4: our paid account out of money.


def claude_says(status: int, body: dict[str, Any]) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda sent: httpx2.Response(status, json=body)


def refused(message: str, **details: str) -> dict[str, Any]:
    error: dict[str, Any] = {"type": "invalid_request_error", "message": message}
    if details:
        error["details"] = details
    return {"type": "error", "error": error}


CLAUDE_MONEY = [
    refused(
        "Your credit balance is too low to access the Anthropic API. Please go to Plans & "
        "Billing to upgrade or purchase credits."
    ),
    refused(
        "You have reached your specified API usage limits. You will regain access on "
        "2027-01-01 at 00:00 UTC.",
        error_code="enforced_spend_limit_reached",
    ),
    refused("You have reached your specified workspace API usage limits."),
    refused("You have reached your API usage limits."),
    refused("Over budget.", error_code="enforced_spend_limit_reached"),
]


def claude_answering(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, body: dict[str, Any]
) -> httpx2.Client:
    settings.CLAUDE_API_KEY = "test-key"
    settings.CLAUDE_BEDROCK_API_KEY = ""
    transport = httpx2.Client(transport=httpx2.MockTransport(claude_says(400, body)))
    sdk = anthropic.Anthropic
    monkeypatch.setattr(
        anthropic, "Anthropic", lambda **options: sdk(http_client=transport, **options)
    )
    return transport


def turn() -> TurnRequest:
    return TurnRequest(
        "produce",
        "claude-opus-5-5",
        "Make the ad.",
        TurnHandoff(conversation=[Said(by="user", text="Hi")], tools=[]),
        (),
    )


@pytest.mark.parametrize("body", CLAUDE_MONEY)
def test_claudes_money_answers_are_refused_for_money_in_turns_and_summaries(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, body: dict[str, Any]
) -> None:
    with claude_answering(monkeypatch, settings, body):
        with pytest.raises(RefusedForMoney) as in_turn:
            AnthropicProvider().take_turn(turn())
        with pytest.raises(RefusedForMoney) as in_summary:
            AnthropicProvider().summarize(turn(), "Summarize")

    assert in_turn.value.service == in_summary.value.service == "Claude"


def test_another_400_from_claude_still_fails_the_request(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    with claude_answering(monkeypatch, settings, refused("messages: field required")):
        with pytest.raises(ModelRequestFailed):
            AnthropicProvider().take_turn(turn())


def test_a_producer_refused_for_money_says_why_and_the_shop_sees_the_usual_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = chat()

    def out_of_money(*_: object) -> None:
        raise RefusedForMoney("Your credit balance is too low", service="Claude")

    monkeypatch.setattr(agent_tasks, "_work_until_it_stops", out_of_money)
    Session.objects.filter(pk=session.pk).update(producer_running=True)
    agent_tasks.run_producer(str(session.pk))

    warnings = Product.objects.get(session=session).warnings
    assert [w["text"] for w in warnings if w["kind"] == notices.PRODUCER_GAVE_UP.name] == [
        "The producer stopped: our Claude account refused for money "
        "(Your credit balance is too low)."
    ]
    assert session.messages.get(role=Message.Role.NOTICE).text == loop.STOPPED


def money(
    service: str,
    session: Session | None = None,
    provider: str = "",
    capture: Any = None,
) -> list[mail.EmailMessage]:
    before = len(mail.outbox)
    with capture(execute=True):
        gateway._say_out_of_money(
            None,
            session,
            service,
            RefusedForMoney(f"{service} said no", service=service),
            provider,
        )
    return list(mail.outbox[before:])


def test_out_of_money_mails_once_a_pacific_day_per_account(
    django_capture_on_commit_callbacks: Any,
) -> None:
    session = chat(User.objects.get(username="owner@example.com"))  # Staff chats count.

    sent = money("Claude", session, capture=django_capture_on_commit_callbacks)
    assert subjects(sent) == ["Out of money: Claude"]
    body = sent[0].body
    assert "Claude said: Claude said no" in body
    assert "Every chat that needs Claude stops until it is topped up." in body
    assert f"https://app.example.com/chats/{session.pk}" in body

    assert money("Claude", capture=django_capture_on_commit_callbacks) == []
    assert subjects(money("fal", capture=django_capture_on_commit_callbacks)) == [
        "Out of money: fal"
    ]
    # The next Pacific day's key is a new one: shown by moving today's out of the way.
    Mailed.objects.filter(kind=stuck_alerts.OUT_OF_MONEY).update(key=Concat("key", Value("-x")))
    assert subjects(money("Claude", capture=django_capture_on_commit_callbacks)) == [
        "Out of money: Claude"
    ]


def test_azure_openai_and_openai_are_named_apart(django_capture_on_commit_callbacks: Any) -> None:
    on_azure = money("OpenAI", provider=AZURE_TEXT, capture=django_capture_on_commit_callbacks)
    on_bedrock = money("OpenAI", provider=BEDROCK_TEXT, capture=django_capture_on_commit_callbacks)
    on_openai = money("OpenAI", provider="openai", capture=django_capture_on_commit_callbacks)

    assert subjects(on_azure) == ["Out of money: Azure OpenAI"]
    assert subjects(on_bedrock) == ["Out of money: Amazon Bedrock"]
    assert subjects(on_openai) == ["Out of money: OpenAI"]


def test_a_firecrawl_402_alerts_and_the_page_read_still_fails(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, django_capture_on_commit_callbacks: Any
) -> None:
    settings.FIRECRAWL_API_KEY = "test-key"
    monkeypatch.setattr(
        "jobs.firecrawl.httpx.post",
        lambda *_, **__: httpx.Response(
            402,
            json={"error": "Insufficient credits to perform this request."},
            request=httpx.Request("POST", "https://api.firecrawl.dev/v2/scrape"),
        ),
    )

    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(firecrawl.FirecrawlFailed):
            firecrawl.scrape({"url": "https://shop.example.com/mug"})

    assert subjects(mail.outbox) == ["Out of money: Firecrawl"]
    assert "Insufficient credits" in mail.outbox[0].body


# A6: a click, send or video failed.


def failed(user: User, minutes: float, *, status: int = 500, **more: Any) -> Row:
    kind = more.pop("kind", Row.Kind.FAILED_CALL)
    details = (
        {"method": "POST", "path": "/api/sessions/x/messages/", "status": status, "said": "Boom"}
        if kind == Row.Kind.FAILED_CALL
        else {"video": "/media/ads/ad1.mp4", "error": 4}
    )
    return Row.objects.create(user=user, kind=kind, at=at(minutes), details=details | more)


def test_a_failed_send_mails_at_once_then_at_most_hourly_listing_the_rest() -> None:
    shipped()
    ring = shop()
    failed(ring, 0)

    sent = run(1)
    assert subjects(sent) == ["Stuck: shop@example.com, something failed in the app"]
    assert "Dec 16, 1:00 AM PT: The app answered 500 to" in sent[0].body
    assert "“Boom”" in sent[0].body
    assert f"https://app.example.com/activity/{ring.pk}" in sent[0].body

    failed(ring, 10)
    failed(ring, 20)
    failed(ring, 30, kind=Row.Kind.VIDEO_FAILED)
    assert run(31) == []
    assert run(60) == []
    later = run(61)
    assert len(later) == 1
    assert later[0].body.count("Dec 16,") == 3
    assert "A video wouldn't load" in later[0].body
    assert run(200) == []


def test_no_answer_signed_out_and_ad_limit_refusals_never_mail() -> None:
    shipped()
    ring = shop()
    failed(ring, 0, status=0)
    failed(ring, 0, status=401)
    failed(ring, 0, status=403, code="ad_limit")
    failed(ring, 0, status=403, code="account_paused")
    staff = User.objects.get(username="owner@example.com")
    failed(staff, 0)

    assert run(5) == []


# A7: the out-of-ads box seen.


def saw_stop(user: User, minutes: float) -> Row:
    return Row.objects.create(user=user, kind=Row.Kind.OUT_OF_ADS_SHOWN, at=at(minutes))


@pytest.fixture
def ad_limit_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (START - timedelta(days=1)).isoformat()


def used_up(user: User, count: int) -> None:
    session = chat(user)
    product = Product.objects.get(session=session)
    for number in range(1, count + 1):
        Job.objects.create(session=session, number=number, product=product, counted_at=at(-10))


def test_the_out_of_ads_box_mails_once_per_allowance(ad_limit_on: None) -> None:
    shipped()
    ring = shop()
    used_up(ring, 3)
    saw_stop(ring, 0)
    saw_stop(ring, 1)  # The page reloaded.

    sent = run(2)
    assert subjects(sent) == ["Stuck: shop@example.com, out of ads"]
    assert "Ads started: 3 of 3 allowed, on free ads." in sent[0].body
    assert "https://app.example.com/people" in sent[0].body
    assert run(3) == []

    # Staff add ads: the old box is no news, and nothing goes while ads are left.
    AdAllowance.objects.create(user=ring, free_ads=5)
    assert run(10) == []
    saw_stop(ring, 20)  # A stale box on another tab, ads still left.
    assert run(21) == []

    used_up(ring, 2)
    saw_stop(ring, 30)
    assert subjects(run(31)) == ["Stuck: shop@example.com, out of ads"]


def test_no_out_of_ads_mail_with_an_open_ask_or_for_staff(ad_limit_on: None) -> None:
    shipped()
    ring = shop()
    used_up(ring, 3)
    MoreAdsAsk.objects.create(user=ring)
    saw_stop(ring, 0)
    saw_stop(User.objects.get(username="owner@example.com"), 0)

    assert run(2) == []


# A8: a sign-up email couldn't be sent.


def test_a_sign_up_email_that_cant_go_mails_staff_once_a_day(
    monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    cache.clear()
    user = shop("new@example.com")

    def fails_once() -> None:
        def refuse(*_: object, **__: object) -> None:
            raise ConnectionError("mail server down")

        with monkeypatch.context() as patched:
            patched.setattr(emails, "send_mail", refuse)
            with django_capture_on_commit_callbacks() as callbacks:
                with pytest.raises(emails.CouldNotSend):
                    emails.send_reset_email("https://app.example.com", user)
        for callback in callbacks:  # The staff email goes once the mail server works again.
            callback()
        cache.clear()

    fails_once()
    assert subjects(mail.outbox) == ["Stuck: a sign-up email couldn't be sent"]
    body = mail.outbox[0].body
    assert "A password reset email to new@example.com couldn't be sent" in body
    assert "the mail server failed: mail server down" in body

    fails_once()
    assert len(mail.outbox) == 1


def test_the_daily_limit_spent_names_the_reason(django_capture_on_commit_callbacks: Any) -> None:
    cache.clear()
    day = f"accounts:mailed-on:{timezone.now():%Y-%m-%d}"
    cache.set(day, emails.DAILY_LIMIT)
    user = shop("forgot@example.com")

    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(emails.CouldNotSend):
            emails.send_reset_email("https://app.example.com", user)

    assert subjects(mail.outbox) == ["Stuck: a sign-up email couldn't be sent"]
    assert "A password reset email to forgot@example.com" in mail.outbox[0].body
    assert "today's limit of 90 emails is spent" in mail.outbox[0].body
    cache.clear()


# A9: the health page.


@pytest.fixture
def roomy_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "activity.health.shutil.disk_usage", lambda _: SimpleNamespace(total=100, used=50, free=50)
    )


def test_the_health_page_is_ok_without_signing_in(client: Client, roomy_disk: None) -> None:
    cache.clear()
    health.checked_in()

    answer = client.get("/api/health/")

    assert answer.status_code == 200
    assert answer.content == b"OK"
    assert "no-store" in answer["Cache-Control"]
    assert client.head("/api/health/").status_code == 200


def test_the_health_page_names_each_failed_check(monkeypatch: pytest.MonkeyPatch) -> None:
    cache.clear()
    now = timezone.now()
    health.checked_in(now - timedelta(minutes=7))
    monkeypatch.setattr(
        "activity.health.shutil.disk_usage", lambda _: SimpleNamespace(total=100, used=91, free=9)
    )
    cache.set(emails.LAST_SENT, (now - timedelta(minutes=30)).isoformat())
    cache.set(emails.LAST_FAILED, (now - timedelta(minutes=12)).isoformat())

    assert health.problems(now) == [
        "worker: last check-in 7 minutes ago",
        "disk: 9% free",
        "email: the last send failed 12 minutes ago",
    ]
    cache.clear()


def test_the_health_page_allows_a_fresh_start_and_a_mended_mail_server(roomy_disk: None) -> None:
    cache.clear()
    now = timezone.now()
    assert health.problems(now, started=time.monotonic()) == []
    assert health.problems(now, started=time.monotonic() - 400) == ["worker: no check-in yet"]

    health.checked_in(now)
    cache.set(emails.LAST_FAILED, (now - timedelta(minutes=12)).isoformat())
    cache.set(emails.LAST_SENT, (now - timedelta(minutes=2)).isoformat())
    assert health.problems(now) == []
    cache.set(emails.LAST_SENT, (now - timedelta(minutes=70)).isoformat())
    cache.set(emails.LAST_FAILED, (now - timedelta(minutes=61)).isoformat())
    assert health.problems(now) == []
    cache.clear()


def test_the_minute_check_in_refreshes_the_worker_time(roomy_disk: None) -> None:
    cache.clear()
    tasks.check_in()
    assert health.problems() == []
    cache.clear()


def test_a_failed_staff_email_counts_as_the_last_send_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache.clear()

    def refuse(*_: object, **__: object) -> None:
        raise ConnectionError("down")

    monkeypatch.setattr(emails, "send_mail", refuse)
    emails.send_to_staff(subject="s", lines=["l"])

    assert cache.get(emails.LAST_FAILED) is not None
    assert cache.get(emails.LAST_SENT) is None
    cache.clear()
