"""Gmail behind the outreach (ticket #2018): an account is connected by its app password, only
the threads Julian began with a "video ad" email are ever opened, a reply is taken in as it
arrives, and an answer goes out in the same thread. Gmail is a local stand-in."""

import json
import logging
import socket
import ssl
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from pathlib import Path
from threading import Thread
from typing import Any
from unittest.mock import MagicMock

import pytest
import sentry_sdk  # noqa: TID251  # what would be sent is caught here, never sent
from django.contrib.auth.models import User
from django.db import OperationalError
from django.test import Client
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper

from activity import sent_days
from chat.models import Session
from outreach import chats, drafts, gmail, gmail_follower, mailboxes, tasks
from outreach.errors import MailboxDown, NotSent
from outreach.models import Draft, Mailbox, OutreachMessage, OutreachThread, SideThread
from tests import fake_gmail
from tests.conftest import signed_in_client
from tests.fake_gmail import ADDRESS, PASSWORD, FakeGmail
from tests.test_activity_shops import video

ME = f"Julian <{ADDRESS}>"
SHOP = "hello@bluelamps.example"
THREAD = 0x18F0A1B2C3D4E5F6
FIRST = "Hi,\n\nI made a video ad of your Blue\nlamp 2.0. If you like it, it's yours.\n\nJulian"
CONNECT = "/api/outreach/gmail/"
SHOWN = "/api/outreach/connections/"


@pytest.fixture
def fake(settings: SettingsWrapper) -> Iterator[FakeGmail]:
    fake = FakeGmail()
    stop = fake_gmail.start(fake)
    settings.GMAIL_IMAP_URL, settings.GMAIL_SMTP_URL = fake.imap_url, fake.smtp_url
    yield fake
    stop()


def an_account() -> Mailbox:
    mailbox = Mailbox(kind=Mailbox.Kind.GMAIL, address=ADDRESS)
    mailbox.set_app_password(PASSWORD)
    mailbox.save()
    return mailbox


def staff() -> Client:
    return signed_in_client(User.objects.create_user("staff@example.com", is_staff=True))


def words() -> list[tuple[str, str, str]]:
    return list(OutreachMessage.objects.values_list("sender", "text", "pile"))


@pytest.mark.django_db
def test_staff_connect_an_account_see_it_and_remove_it(
    fake: FakeGmail, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client = staff()
    typed = {"address": f" {ADDRESS.title()} ", "password": "abcd efgh\u00a0ijkl mnop"}
    connected = client.post(CONNECT, typed, content_type="application/json")
    assert connected.status_code == 204, connected.content

    mailbox = Mailbox.objects.get()
    shown = client.get(SHOWN)
    row = {"id": mailbox.pk, "address": ADDRESS, "connected": True, "problem": ""}
    assert shown.json()["gmail"] == [{**row, "last_checked_at": None, "threads": 0}]

    fake.put(THREAD, ME, SHOP, FIRST)
    mailboxes.check(mailbox)
    after = client.get(SHOWN)
    assert after.json()["gmail"][0]["threads"] == 1
    assert after.json()["gmail"][0]["last_checked_at"] is not None

    said = (connected.content + shown.content + after.content).decode() + caplog.text
    assert PASSWORD not in said and "abcd efgh" not in said

    assert client.delete(f"{CONNECT}{mailbox.pk}/").status_code == 204
    assert client.get(SHOWN).json()["gmail"] == []
    mailbox.refresh_from_db()
    assert mailbox.app_password_encrypted == ""
    # Its threads stay: they say who must never be written to again.
    assert mailbox.threads.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("typed", "refusal", "reason"),
    [
        ({"address": "jo"}, "", "Type the whole Gmail address."),
        ({"address": "jo@gmäil.example"}, "", "Type the whole Gmail address."),
        (
            {"password": "my normal password1"},
            "",
            "An app password is 16 letters. Copy the whole one from Google.",
        ),
        ({"password": "z" * 16}, "", "Gmail says the address or the app password is wrong."),
        (
            {},
            "[ALERT] Application-specific password required: https://g.example (Failure)",
            "Gmail wants an app password here, not the account's normal password. "
            "Make one at myaccount.google.com/apppasswords.",
        ),
        (
            {},
            "[ALERT] Your account is not enabled for IMAP use. (Failure)",
            "Gmail says IMAP is turned off for this account. Turn it on in Gmail's settings.",
        ),
        (
            {},
            "[ALERT] Your school said no. (Failure)",
            "Gmail refused this account: Your school said no.",
        ),
    ],
)
def test_a_refused_account_says_why_and_is_not_kept(
    fake: FakeGmail,
    caplog: pytest.LogCaptureFixture,
    typed: dict[str, str],
    refusal: str,
    reason: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    fake.refusal = refusal
    asked = {"address": ADDRESS, "password": PASSWORD, **typed}
    answer = staff().post(CONNECT, asked, content_type="application/json")
    assert (answer.status_code, answer.json()) == (400, {"detail": reason})
    assert not Mailbox.objects.filter(kind=Mailbox.Kind.GMAIL).exists()
    assert asked["password"] not in answer.content.decode() + caplog.text


@pytest.mark.django_db
def test_an_account_that_hides_all_mail_or_a_silent_gmail_says_so(
    fake: FakeGmail, settings: SettingsWrapper
) -> None:
    fake.hides_all_mail = True
    with pytest.raises(gmail.GmailRefused, match="Show in IMAP"):
        mailboxes.connect_gmail(ADDRESS, PASSWORD)
    settings.GMAIL_IMAP_URL = "imap://127.0.0.1:1"
    with pytest.raises(gmail.GmailError, match="isn't answering"):
        mailboxes.connect_gmail(ADDRESS, PASSWORD)


@pytest.mark.django_db
def test_only_staff_may_connect_or_remove() -> None:
    mailbox = an_account()
    shop = signed_in_client(User.objects.create_user("shop@example.com"))
    for client, status in ((shop, 403), (Client(), 401)):
        assert client.post(CONNECT, {}, content_type="application/json").status_code == status
        assert client.delete(f"{CONNECT}{mailbox.pk}/").status_code == status
    assert mailboxes.connected_gmail().count() == 1


@pytest.mark.django_db
def test_an_outreach_thread_is_followed_and_its_replies_taken_in(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, f"Hello <{SHOP}>", FIRST)
    mailbox = an_account()
    mailboxes.check(mailbox)

    thread = OutreachThread.objects.get()
    assert (thread.shop_email, thread.shop_name, thread.website, thread.product_name) == (
        SHOP,
        "Bluelamps",
        "bluelamps.example",
        "Blue lamp 2.0",
    )
    assert (thread.inbox, thread.subject) == (ADDRESS, "Blue lamp")
    # The very shape Julian names a shop's chat with.
    assert thread.open_url == (
        f"https://mail.google.com/mail/?authuser={ADDRESS}#all/18f0a1b2c3d4e5f6"
    )

    fake.put(
        THREAD,
        "=?utf-8?q?Anne=2C_Blue_Lamps?= <anne@people.example>",
        ADDRESS,
        "<p>Yes!</p>",
        headers="Reply-To: orders@bluelamps.example\n",
        kind="text/html",
    )
    fake.put(THREAD, ME, SHOP, "Here it is", headers="In-Reply-To: <2@mail.example>\n")
    alias = "Julian <julian@other.example>"
    fake.put(THREAD, alias, SHOP, "From my other address", labels=r'"\\Sent"')
    fake.put(THREAD, ME, SHOP, "Not sent yet", labels=r'"\\Draft"')
    mailboxes.check(mailbox)
    mailboxes.check(mailbox)

    first = FIRST.replace("\r", "")
    assert words() == [
        ("julian", first, ""),
        ("shop", "Yes!", "not_sorted"),
        ("julian", "Here it is", ""),
        ("julian", "From my other address", ""),
    ]
    thread.refresh_from_db()
    assert thread.shop_name == "Blue Lamps"
    reply = OutreachMessage.objects.get(sender="shop")
    assert reply.answer_to == "orders@bluelamps.example"
    assert (reply.external_id, reply.at) == ("<2@mail.example>", fake.mails[1].at)


@pytest.mark.django_db
def test_no_other_mail_is_opened_or_kept(fake: FakeGmail) -> None:
    friend = "Friend <friend@mail.example>"
    fake.put(1, friend, ADDRESS, "Can you make a video ad?")
    fake.put(1, ME, friend, "What video ad?", headers="In-Reply-To: <1@mail.example>\n")
    fake.put(2, ME, friend, "Dinner tonight?")
    fake.put(2, friend, ADDRESS, "Yes")
    fake.put(2, ME, friend, "Watch this video ad", headers="In-Reply-To: <4@mail.example>\n")
    fake.put(4, ME, friend, "Lunch tomorrow?")
    mailbox = an_account()
    with gmail.Inbox(ADDRESS, PASSWORD) as inbox:
        gmail.take_in_new(mailbox, inbox)
        fake.put(2, friend, ADDRESS, "Nice video ad")
        fake.put(2, ME, friend, "One more video ad", headers="In-Reply-To: <4@mail.example>\n")
        fake.put(3, friend, ADDRESS, "A new video ad")
        gmail.take_in_new(mailbox, inbox)

    assert fake.opened == []
    assert not OutreachThread.objects.exists()
    # Of all this mail, only the threads' numbers were asked for.
    asked = {one.rpartition(" ")[2] for one in fake.commands if one.startswith("UID FETCH")}
    assert asked == {"(X-GM-THRID)"}
    # And nothing in the account can be changed: All Mail is only ever looked at.
    assert not any(one.startswith("SELECT") for one in fake.commands)


@pytest.mark.django_db
def test_an_email_that_says_video_ads_begins_an_outreach_thread(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, "I made 3 video ads of your Pick Variety Pack.")
    fake.put(THREAD, SHOP, ADDRESS, "Yes")
    mailboxes.check(an_account())
    assert OutreachThread.objects.get().product_name == "Pick Variety Pack"
    assert [text for _, text, _ in words()][1:] == ["Yes"]


@pytest.mark.django_db
def test_threads_missed_by_the_old_search_come_in_without_connecting_again(
    fake: FakeGmail,
) -> None:
    """The search missed "video ads" until Dec 22 2026: an account checked before that has all
    of its mail searched once more, on whichever connection, then only the last days."""
    fake.put(1, "Old name <" + ADDRESS + ">", SHOP, FIRST).at -= timedelta(days=20)
    mailbox = an_account()
    mailbox.last_checked_at = timezone.now()
    mailbox.uid_validity, mailbox.next_uid = fake.numbering, 2
    mailbox.save()
    newer = OutreachThread.objects.create(mailbox=mailbox, external_id="2", shop_email=SHOP)
    newer.messages.create(sender="julian", external_id="<2>", text=FIRST, at=timezone.now())
    Mailbox.objects.update(sender_name="Julian")
    for _ in range(2):
        mailbox.refresh_from_db()
        mailboxes.check(mailbox)
    assert OutreachThread.objects.count() == 2
    searches = [one for one in fake.commands if "in:sent" in one]
    assert ["after:" in one for one in searches] == [False, True]
    # The old email doesn't bring back the name he had then.
    assert mailbox.sender_name == "Julian"


@pytest.mark.django_db
def test_an_answer_to_a_deleted_email_is_not_a_first_email(fake: FakeGmail) -> None:
    fake.put(1, ME, SHOP, "A video ad", headers="In-Reply-To: <gone@mail.example>\n")
    mailboxes.check(an_account())
    assert fake.opened == []
    assert not OutreachThread.objects.exists()


@pytest.mark.django_db
def test_a_thread_gmail_found_that_does_not_say_video_ad_is_not_kept(
    fake: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fake_gmail.Mail, "says", lambda mail, phrase: True)
    fake.put(1, ME, SHOP, "The video adapter")
    fake.put(1, SHOP, ADDRESS, "Paid")
    mailboxes.check(an_account())
    assert fake.opened == [1]
    assert not OutreachThread.objects.exists()


@pytest.mark.django_db
def test_a_check_cut_short_loses_nothing(fake: FakeGmail, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in (1, 2):
        fake.put(number, ME, f"a@shop{number}.example", FIRST)
    mailbox = an_account()
    real = gmail.Inbox.email

    def fails_on_the_second(inbox: gmail.Inbox, uid: int) -> Any:
        if uid == 2:
            raise gmail.GmailError("cut")
        return real(inbox, uid)

    with monkeypatch.context() as patched:
        patched.setattr(gmail.Inbox, "email", fails_on_the_second)
        with pytest.raises(gmail.GmailError):
            mailboxes.check(mailbox)
    fake.put(1, SHOP, ADDRESS, "Yes")
    mailbox.refresh_from_db()
    mailboxes.check(mailbox)
    assert [thread.messages.count() for thread in OutreachThread.objects.order_by("pk")] == [2, 1]


@pytest.mark.django_db
def test_an_email_that_cannot_be_kept_holds_up_none_and_is_tried_again(
    fake: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.put(1, ME, SHOP, FIRST)
    mailbox = an_account()
    mailboxes.check(mailbox)
    fake.put(1, SHOP, ADDRESS, "Odd")
    fake.put(1, SHOP, ADDRESS, "Stuck")
    fake.put(1, SHOP, ADDRESS, "Yes")
    fake.put(2, ME, "a@shop2.example", FIRST)
    fake.put(3, ME, "a@shop3.example", FIRST)
    fake.stuck = {3, 5}
    real = gmail._read

    def odd(about: bytes, whole: bytes) -> gmail.Email:
        email = real(about, whole)
        return replace(email, text="\x00") if email.text == "Odd" else email

    with monkeypatch.context() as patched:
        patched.setattr(gmail, "_read", odd)
        mailboxes.check(mailbox)
        assert [text for sender, text, _ in words() if sender == "shop"] == ["Yes"]
        assert OutreachThread.objects.count() == 2
        aside = mailbox.to_retry.order_by("external_id").values_list("external_id", flat=True)
        assert list(aside) == ["email 7:2", "email 7:3", "thread 2"]

    fake.stuck = set()
    mailboxes.check(mailbox)
    assert [text for sender, text, _ in words() if sender == "shop"] == ["Odd", "Stuck", "Yes"]
    assert OutreachThread.objects.count() == 3
    assert mailbox.to_retry.count() == 0


@pytest.mark.django_db
def test_a_reply_with_a_broken_header_is_kept(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    fake.put(THREAD, SHOP, ADDRESS, "Yes please", subject="=?utf-8?B?SGVsbG8gd?=")
    mailboxes.check(an_account())
    assert [text for _, text, _ in words()][1:] == ["Yes please"]


@pytest.mark.django_db
def test_mail_numbered_anew_is_read_again(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    mailbox = an_account()
    mailboxes.check(mailbox)
    fake.put(THREAD, SHOP, ADDRESS, "Yes")
    mailbox.next_uid = 900
    mailbox.save()
    fake.numbering = 8
    mailboxes.check(mailbox)
    assert [text for _, text, _ in words()][1:] == ["Yes"]


@pytest.mark.django_db
def test_an_account_removed_during_its_first_read_is_read_no_further(
    fake: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in (1, 2, 3):
        fake.put(number, ME, f"a@shop{number}.example", FIRST)
    mailbox = an_account()
    real = gmail._follow

    def then_removed(*asked: Any) -> None:
        real(*asked)
        mailboxes.remove_gmail(Mailbox.objects.get(pk=mailbox.pk))

    monkeypatch.setattr(gmail, "_follow", then_removed)
    mailboxes.check(mailbox)
    assert OutreachThread.objects.count() == 1


@pytest.mark.django_db
def test_a_reply_is_heard_of_as_it_arrives(
    fake: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The follower takes a reply in on Gmail's word, not after its half minute, and stops
    once the account is removed."""
    fake.put(THREAD, ME, SHOP, FIRST)
    mailbox = an_account()
    saved = mailbox.app_password_encrypted
    monkeypatch.setattr(gmail_follower, "close_old_connections", lambda: None)
    fake.while_waiting = lambda: fake.put(THREAD, SHOP, ADDRESS, f"Reply {len(fake.mails)}")
    real = gmail_follower._still_connected

    def until_two_replies(mailbox_id: int, password: str) -> Mailbox | None:
        if OutreachMessage.objects.filter(sender="shop").count() == 2:
            mailboxes.remove_gmail(Mailbox.objects.get(pk=mailbox_id))
        return real(mailbox_id, password)

    monkeypatch.setattr(gmail_follower, "_still_connected", until_two_replies)
    monkeypatch.setattr(gmail_follower, "CHECK_SECONDS", 20.0)
    queued: list[int] = []
    monkeypatch.setattr(
        tasks.sort_and_answer, "apply_async", lambda args, **options: queued.append(*args)
    )
    gmail_follower.follow(mailbox.pk, saved)
    assert [text for sender, text, _ in words() if sender == "shop"] == ["Reply 1", "Reply 2"]
    # Each is sorted at once, not at the next half minute.
    assert set(queued) == set(
        OutreachMessage.objects.filter(sender="shop").values_list("pk", flat=True)
    )
    # One connection served all of it.
    assert len([one for one in fake.commands if one.startswith("LOGIN")]) == 1


@pytest.mark.django_db
def test_an_account_refused_later_says_so_until_it_works_again(
    fake: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> None:
    mailbox = an_account()
    fake.refusal = "[AUTHENTICATIONFAILED] Invalid credentials (Failure)"

    class Waiting(Exception):
        pass

    def wait(seconds: float) -> None:
        raise Waiting

    monkeypatch.setattr(gmail_follower, "close_old_connections", lambda: None)
    monkeypatch.setattr("outreach.gmail_follower.time.sleep", wait)
    with pytest.raises(Waiting):
        gmail_follower.follow(mailbox.pk, mailbox.app_password_encrypted)
    client = staff()
    row = client.get(SHOWN).json()["gmail"][0]
    assert (row["connected"], row["problem"]) == (
        False,
        "Gmail says the address or the app password is wrong.",
    )
    fake.refusal = ""
    mailbox.refresh_from_db()
    mailboxes.check(mailbox)
    assert client.get(SHOWN).json()["gmail"][0]["connected"] is True

    Mailbox.objects.update(app_password_encrypted="not ours")
    row = client.get(SHOWN).json()["gmail"][0]
    assert (row["connected"], row["problem"]) == (
        False,
        "Its app password can't be read any more. Connect it again.",
    )


@pytest.mark.django_db
def test_a_silent_gmail_is_told_of_the_second_time_and_never_about_a_new_password(
    settings: SettingsWrapper, monkeypatch: pytest.MonkeyPatch
) -> None:
    mailbox = an_account()
    old = mailbox.app_password_encrypted
    problems = []

    def wait(seconds: float) -> None:
        mailbox.refresh_from_db()
        problems.append(mailbox.problem)
        if len(problems) == 2:
            mailbox.set_app_password(PASSWORD)
            mailbox.problem = ""
            mailbox.save()

    monkeypatch.setattr(gmail_follower, "close_old_connections", lambda: None)
    monkeypatch.setattr("outreach.gmail_follower.time.sleep", wait)
    # Returns by itself: another follower has the account connected again.
    gmail_follower.follow(mailbox.pk, old)
    assert problems == ["", "Gmail isn't answering right now. AdForge keeps trying."]
    gmail_follower._say(mailbox.pk, old, "Old news")
    mailbox.refresh_from_db()
    assert mailbox.problem == ""


@pytest.mark.django_db
def test_every_connected_account_gets_a_follower(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stopped(Exception):
        pass

    mailbox = an_account()
    Mailbox.objects.create(kind=Mailbox.Kind.GMAIL, address="removed@gmail.example")
    followed: list[tuple[int, str]] = []
    looks = []

    def look_again(seconds: float) -> None:
        looks.append(seconds)
        if len(looks) == 3:
            raise Stopped

    class Follower:
        def __init__(self, target: Any, args: tuple[int, str], daemon: bool) -> None:
            self.args = args

        def start(self) -> None:
            followed.append(self.args)

        def is_alive(self) -> bool:
            return True

    monkeypatch.setattr(gmail_follower, "Thread", Follower)
    monkeypatch.setattr(gmail_follower, "close_old_connections", lambda: None)
    monkeypatch.setattr("outreach.gmail_follower.time.sleep", look_again)
    with pytest.raises(Stopped):
        gmail_follower.follow_all()
    assert followed == [(mailbox.pk, mailbox.app_password_encrypted)]


@pytest.mark.django_db
def test_connecting_again_takes_the_new_password_and_makes_no_second_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gmail, "Inbox", lambda address, password: MagicMock())
    first = mailboxes.connect_gmail("jo.sender@gmail.com", "a" * 16)
    Mailbox.objects.update(problem="It stopped")
    again = mailboxes.connect_gmail("josender@googlemail.com", "b" * 16)
    assert (again.pk, again.address) == (first.pk, "jo.sender@gmail.com")
    again.refresh_from_db()
    assert (again.app_password(), again.problem) == ("b" * 16, "")
    # Elsewhere a dot is a letter like any other.
    assert mailboxes.connect_gmail("jo.x@school.example", "c" * 16).pk != (
        mailboxes.connect_gmail("jox@school.example", "c" * 16).pk
    )


@pytest.mark.django_db
def test_a_crash_while_connecting_never_sends_the_password_to_sentry(
    fake: FakeGmail, sentry_events: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_: Any, **__: Any) -> None:
        raise OperationalError("restarting")

    client = staff()
    typed = {"address": ADDRESS, "password": PASSWORD}
    monkeypatch.setattr(Mailbox, "save", fails)
    try:
        client.post(CONNECT, typed, content_type="application/json")
    except OperationalError as error:
        sentry_sdk.capture_exception(error)
    monkeypatch.setattr("imaplib.IMAP4.login", fails)
    try:
        gmail.Inbox(ADDRESS, PASSWORD)
    except gmail.GmailError as error:
        sentry_sdk.capture_exception(error)
    # Every variable of our own code and of what it calls. (The test's client holds it too.)
    frames: list[dict[str, Any]] = []
    for event in sentry_events:
        for crash in event["exception"]["values"]:
            called = crash["stacktrace"]["frames"]
            ours = [n for n, one in enumerate(called) if one["module"].startswith("outreach.")]
            frames += called[ours[0] :] if ours else []
    assert {"outreach.connections", "outreach.gmail"} <= {one["module"] for one in frames}
    assert PASSWORD not in json.dumps(frames, default=str)


@pytest.mark.django_db
def test_a_server_that_is_not_gmail_never_gets_the_password(
    tmp_path: Path, settings: SettingsWrapper
) -> None:
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1"]
        + ["-subj", "/CN=not-gmail.example", "-keyout", "key", "-out", "cert"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert", tmp_path / "key")
    listening = socket.create_server(("127.0.0.1", 0))
    greeted: list[bool] = []

    def serve() -> None:
        for _ in range(2):
            taken, _address = listening.accept()
            with taken:
                try:
                    context.wrap_socket(taken, server_side=True)
                    greeted.append(True)
                except OSError:
                    greeted.append(False)

    server = Thread(target=serve, daemon=True)
    server.start()
    port = listening.getsockname()[1]
    settings.GMAIL_IMAP_URL = f"imaps://127.0.0.1:{port}"
    settings.GMAIL_SMTP_URL = f"smtps://127.0.0.1:{port}"
    with pytest.raises(gmail.GmailError):
        gmail.Inbox(ADDRESS, PASSWORD)
    with pytest.raises(NotSent):
        gmail._open_smtp(an_account())
    server.join(10)
    listening.close()
    # Turned away while saying hello, before any word of ours.
    assert greeted == [False, False]


@pytest.mark.django_db
def test_an_answer_goes_out_in_the_same_thread_and_is_kept_once(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST, subject="Blaue Lämpchen")
    fake.put(THREAD, f"Blue Lamps <{SHOP}>", ADDRESS, "Yes")
    fake.put(THREAD, "Mail Delivery <mailer-daemon@mail.example>", ADDRESS, "Not delivered")
    mailbox = an_account()
    mailboxes.check(mailbox)
    text = "Hi,\n\nHere: https://a.example/é\n" + "A long line. " * 100
    sent = mailboxes.reply(OutreachThread.objects.get(), text.strip())

    raw = fake.mails[-1].raw
    mail = message_from_bytes(raw)
    assert (mail["From"], mail["To"]) == (ME, SHOP)
    assert gmail._header(mail, "Subject") == "Re: Blaue Lämpchen"
    # What threads it, in Gmail and at the shop.
    assert mail["In-Reply-To"] == "<2@mail.example>"
    assert " ".join(mail["References"].split()) == (
        "<1@mail.example> <3@mail.example> <2@mail.example>"
    )
    assert gmail._words(mail) == text.strip()
    assert fake.mails[-1].thread == THREAD
    assert (sent.sender, sent.external_id) == ("julian", mail["Message-ID"])

    mailboxes.check(mailbox)
    assert OutreachMessage.objects.filter(sender="julian").count() == 2

    # Gmail may give an email a new id: it is still the one we sent.
    old = f"Message-ID: {sent.external_id}".encode()
    assert old in raw
    fake.mails[-1].raw = raw.replace(
        old, b"Message-ID: <new@mail.example>\r\nX-Google-Original-" + old
    )
    fake.mails.append(fake.mails[-1].__class__(**{**vars(fake.mails[-1]), "uid": 5}))
    mailboxes.check(mailbox)
    assert OutreachMessage.objects.filter(sender="julian").count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("answer", "refusal", "may_have_gone"),
    [
        ("550 5.4.5 Daily sending limit reached", "", False),
        ("", "", True),
        ("250 OK", "no", False),
    ],
)
def test_a_failed_answer_says_if_it_may_have_gone(
    fake: FakeGmail, settings: SettingsWrapper, answer: str, refusal: str, may_have_gone: bool
) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    mailboxes.check(an_account())
    fake.smtp_answer, fake.refusal = answer, refusal
    with pytest.raises(NotSent) as failed:
        mailboxes.reply(OutreachThread.objects.get(), "Hi")
    assert failed.value.may_have_gone is may_have_gone
    assert PASSWORD not in str(failed.value)
    assert len(words()) == 1

    settings.GMAIL_SMTP_URL = "smtp://127.0.0.1:1"
    with pytest.raises(NotSent) as failed:
        mailboxes.reply(OutreachThread.objects.get(), "Hi")
    assert failed.value.may_have_gone is False


@pytest.mark.django_db
def test_an_email_that_went_but_was_not_kept_may_have_gone(
    fake: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    mailboxes.check(an_account())

    def fails(*_: Any, **__: Any) -> None:
        raise OperationalError("restarting")

    monkeypatch.setattr(OutreachMessage.objects, "get_or_create", fails)
    with pytest.raises(NotSent) as failed:
        mailboxes.reply(OutreachThread.objects.get(), "Hi")
    assert failed.value.may_have_gone is True
    assert len(fake.mails) == 2


@pytest.mark.django_db
def test_what_an_account_sent_is_counted_without_opening_any(fake: FakeGmail) -> None:
    mailbox = an_account()
    fake.put(THREAD, ME, SHOP, FIRST)
    fake.put(THREAD, SHOP, ADDRESS, "Yes")
    fake.put(99, ME, "friend@mail.example", "Lunch?")
    thread = OutreachThread.objects.create(mailbox=mailbox, external_id="1", shop_email=SHOP)
    now = datetime.now(UTC)
    assert mailboxes.sent_since(thread, now - timedelta(days=1)) == (2, 2)
    assert mailboxes.sent_since(thread, now) == (0, 0)
    assert fake.opened == []


@pytest.mark.django_db
def test_an_answer_never_goes_to_a_machine(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    fake.put(THREAD, SHOP, ADDRESS, "Yes")
    fake.put(THREAD, "bot@desk.example", ADDRESS, "We got your email")
    mailboxes.check(an_account())
    OutreachMessage.objects.filter(answer_to="bot@desk.example").update(pile="machine")
    mailboxes.reply(OutreachThread.objects.get(), "Hi")
    assert message_from_bytes(fake.mails[-1].raw)["To"] == SHOP


@pytest.mark.django_db
def test_an_answer_can_be_to_an_older_email_once_the_thread_is_read_anew(
    fake: FakeGmail,
) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    fake.put(THREAD, SHOP, ADDRESS, "Yes")
    mailboxes.check(an_account())
    thread = OutreachThread.objects.get()
    fake.put(THREAD, "anne@bluelamps.example", ADDRESS, "One more thing")
    mailboxes.refresh(thread)
    assert [text for _, text, _ in words()][1:] == ["Yes", "One more thing"]
    mailboxes.reply(thread, "Hi", to=OutreachMessage.objects.get(text="Yes"))
    mail = message_from_bytes(fake.mails[-1].raw)
    assert (mail["To"], mail["In-Reply-To"]) == (SHOP, "<2@mail.example>")

    # Something of the thread that can't be read may be a no: whoever asks must know.
    fake.put(THREAD, SHOP, ADDRESS, "No")
    fake.stuck = {5}
    with pytest.raises(MailboxDown):
        mailboxes.refresh(thread)


# --- Replies in a Gmail thread of their own ---

SIDE = 0x18F0A1B2C3D4FFFF


def sides() -> list[str]:
    """The emails taken in from other Gmail threads than the followed ones."""
    kept = OutreachMessage.objects.exclude(side_thread=None)
    return list(kept.values_list("text", flat=True))


@pytest.mark.django_db
def test_a_reply_in_a_thread_of_its_own_joins_and_is_answered_there(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    fake.put(1, "Friend <friend@mail.example>", ADDRESS, "Your video ad", subject="Blue lamp")
    # Another person at the shop's own site.
    helpdesk = "Maria <maria@help.bluelamps.example>"
    fake.put(SIDE, helpdesk, ADDRESS, "Yes please", subject="Re: Re: BLUE  lamp | Ref# 7")
    mailbox = an_account()
    mailboxes.check(mailbox)

    thread = OutreachThread.objects.get()
    assert [text for _, text, _ in words()][1:] == ["Yes please"] == sides()
    assert 2 not in fake.opened
    # Where "Open thread" leads, and a chat named with that link is this shop's too.
    assert thread.open_url == gmail.open_url(ADDRESS, str(SIDE))
    session = Session.objects.create(name=thread.open_url)
    assert chats.Shops().of(session).thread == thread.pk
    assert chats.for_shop([thread], chats.Shops()) == session

    mailboxes.reply(thread, "Here it is")
    mail = message_from_bytes(fake.mails[-1].raw)
    assert (mail["To"], mail["Subject"]) == (
        "maria@help.bluelamps.example",
        "Re: BLUE lamp | Ref# 7",
    )
    assert (mail["In-Reply-To"], mail["References"]) == ("<3@mail.example>", "<3@mail.example>")
    assert fake.mails[-1].thread == SIDE

    # The thread is followed from now on, Julian's own emails in it too.
    fake.put(SIDE, ME, SHOP, "By hand", subject="Re: Blue lamp")
    fake.put(SIDE, SHOP, ADDRESS, "Thanks", subject="Re: Blue lamp")
    mailboxes.check(mailbox)
    assert set(sides()) == {"Yes please", "Here it is", "By hand", "Thanks"}


@pytest.mark.django_db
def test_a_video_typed_by_hand_in_such_a_thread_is_on_the_day_it_went(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST).at -= timedelta(days=9)
    shown = video(User.objects.create_user("julian@example.com", is_staff=True))
    fake.put(SIDE, SHOP, ADDRESS, "Yes please", subject="Re: Re: Blue lamp")
    link = f"Here it is: https://app.example/watch/{shown.token}"
    fake.put(SIDE, ME, SHOP, link, subject="Re: Blue lamp")
    mailboxes.check(an_account())

    ((day,), missed) = sent_days.by_day("https://app.example").values()
    (row,) = day["not_opened"]
    assert (day["counts"]["sent"], row["typed_by_hand"]) == (1, True)
    assert "Gmail" in row["sent"] and missed["videos"] == 0
    # The video's page leads to this shop's account and to no other's.
    assert chats.thread_of_link(shown) == OutreachThread.objects.get()


@pytest.mark.django_db
def test_a_shops_newsletter_is_not_kept_and_is_opened_once(fake: FakeGmail) -> None:
    fake.put(1, SHOP, ADDRESS, "Before we wrote", subject="Blue lamp")
    fake.put(THREAD, ME, SHOP, FIRST)
    fake.put(2, SHOP, ADDRESS, "All lamps 30% off", subject="Big sale")
    # Its own subject is too short to say anything within another word.
    fake.put(3, ME, "a@ohm.example", FIRST, subject="Re")
    fake.put(4, "a@ohm.example", ADDRESS, "New resistors", subject="Fresh stock")
    mailbox = an_account()
    with gmail.Inbox(ADDRESS, PASSWORD) as inbox:
        gmail.take_in_new(mailbox, inbox)
        inbox.tried_again_at = None
        gmail.take_in_new(mailbox, inbox)
    assert (fake.opened.count(3), fake.opened.count(5)) == (1, 1)
    assert (sides(), OutreachMessage.objects.count()) == ([], 2)


@pytest.mark.django_db
def test_the_search_looks_at_all_mail_once_then_every_ten_minutes_at_the_last_days(
    fake: FakeGmail,
) -> None:
    fake.put(THREAD, ME, SHOP, FIRST).at -= timedelta(days=30)
    fake.put(SIDE, SHOP, ADDRESS, "Yes", subject="Re: Blue lamp").at -= timedelta(days=20)
    mailbox = an_account()
    with gmail.Inbox(ADDRESS, PASSWORD) as inbox:
        gmail.take_in_new(mailbox, inbox)
        assert sides() == ["Yes"]
        gmail.take_in_new(mailbox, inbox)
        inbox.tried_again_at = None
        gmail.take_in_new(mailbox, inbox)
    asked = [int(one.rpartition("after:")[2][:-1]) for one in fake.commands if "{from:" in one]
    # From shortly before the last search on, once there was one.
    first = int(fake.mails[0].at.timestamp())
    assert len(asked) == 2 and asked[0] == first < asked[1]


@pytest.mark.django_db
def test_nothing_goes_out_before_a_reply_elsewhere_was_looked_for(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    mailboxes.check(an_account())
    thread = OutreachThread.objects.get()
    fake.put(SIDE, SHOP, ADDRESS, "No, thanks", subject="Re: Blue lamp")
    mailboxes.refresh(thread)
    assert sides() == ["No, thanks"]
    # One that can't be read may be a no: whoever asks must know. It comes in later.
    fake.put(SIDE + 1, SHOP, ADDRESS, "Really no", subject="Re: Blue lamp")
    fake.stuck = {3}
    with pytest.raises(MailboxDown):
        mailboxes.refresh(thread)
    fake.stuck = set()
    mailboxes.check(thread.mailbox)
    assert sides() == ["No, thanks", "Really no"]
    assert not thread.mailbox.to_retry.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("wrote_to", "sender", "joins"),
    [
        ("shop@gmail.com", "shop@gmail.com", True),
        ("shop@gmail.com", "someone@gmail.com", False),
        ("shop@yahoo.com.br", "someone@yahoo.com.br", False),
        ("shop@comcast.net", "someone@comcast.net", False),
    ],
)
def test_on_a_public_mail_service_only_the_shops_own_address_counts(
    fake: FakeGmail, wrote_to: str, sender: str, joins: bool
) -> None:
    fake.put(THREAD, ME, wrote_to, FIRST)
    fake.put(SIDE, sender, ADDRESS, "Yes", subject="Re: Blue lamp")
    mailboxes.check(an_account())
    assert sides() == (["Yes"] if joins else [])
    assert (2 in fake.opened) is joins


@pytest.mark.django_db
def test_of_two_threads_with_a_shop_the_reply_joins_the_right_one(fake: FakeGmail) -> None:
    fake.put(1, ME, SHOP, FIRST, subject="Blue lamp")
    fake.put(2, ME, SHOP, "A video ad of your Red lamp", subject="Red lamp")
    fake.put(11, SHOP, ADDRESS, "The blue one", subject="Re: Blue lamp")
    fake.put(12, SHOP, ADDRESS, "> video ad\nThe last one", subject="Your ticket")
    fake.put(3, ME, SHOP, "A video ad of your Green lamp", subject="Green lamp")
    mailboxes.check(an_account())
    joined = SideThread.objects.values_list("external_id", "thread__external_id")
    assert dict(joined) == {"11": "1", "12": "2"}


@pytest.mark.django_db
def test_an_outreach_thread_not_followed_yet_is_no_side_thread(fake: FakeGmail) -> None:
    fake.put(1, ME, SHOP, FIRST)
    mailbox = an_account()
    mailboxes.check(mailbox)
    fake.put(2, ME, SHOP, FIRST)
    fake.put(2, SHOP, ADDRESS, "Yes", subject="Re: Blue lamp")
    mailboxes.refresh(OutreachThread.objects.get())
    mailboxes.check(mailbox)
    assert (OutreachThread.objects.count(), SideThread.objects.count()) == (2, 0)


@pytest.mark.django_db
def test_an_answer_never_goes_under_a_machines_email_in_a_thread_of_its_own(
    fake: FakeGmail,
) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    fake.put(SIDE, "no-reply@bluelamps.example", ADDRESS, "We got it", subject="Re: Blue lamp")
    mailboxes.check(an_account())
    OutreachMessage.objects.filter(sender="shop").update(pile="machine")
    # As Send on a draft does: it names the reply that To send shows, here the machine's.
    thread = OutreachThread.objects.get()
    draft = Draft.objects.create(
        thread=thread,
        kind=Draft.Kind.ASKED_FOR,
        text="Hi",
        written_at=timezone.now(),
        last_message=drafts.newest_message(thread),
    )
    drafts.send(draft.pk, "Hi", User.objects.create_user("staff@example.com", is_staff=True))
    mail = message_from_bytes(fake.mails[-1].raw)
    assert (mail["To"], mail["In-Reply-To"]) == (SHOP, "<1@mail.example>")
    # No email of the machine's thread among them either.
    assert mail["References"] == "<1@mail.example>"


@pytest.mark.django_db
def test_an_old_reply_put_aside_stops_a_send_and_comes_in_later(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST).at -= timedelta(days=30)
    fake.put(SIDE, SHOP, ADDRESS, "No, stop", subject="Re: Blue lamp").at -= timedelta(days=9)
    fake.stuck = {2}
    mailbox = an_account()
    mailboxes.check(mailbox)
    with pytest.raises(MailboxDown):
        mailboxes.refresh(OutreachThread.objects.get())
    # Also when Gmail numbered its mail anew meanwhile, or not.
    fake.stuck = set()
    mailboxes.check(mailbox)
    assert sides() == ["No, stop"]
    OutreachMessage.objects.filter(sender="shop").delete()
    SideThread.objects.all().delete()
    fake.numbering += 1
    mailboxes.check(mailbox)
    assert sides() == ["No, stop"]


@pytest.mark.django_db
def test_a_thread_cut_short_while_it_joins_loses_no_email(
    fake: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    for text in ("Yes", "And in red?"):
        fake.put(SIDE, SHOP, ADDRESS, text, subject="Re: Blue lamp")
    mailbox = an_account()
    real = gmail._keep

    def cut(*given: Any) -> None:
        if given[2].text != FIRST:
            raise gmail.GmailError("cut")
        real(*given)

    with monkeypatch.context() as patched:
        patched.setattr(gmail, "_keep", cut)
        mailboxes.check(mailbox)
    assert (SideThread.objects.count(), sides()) == (1, [])
    mailboxes.check(mailbox)
    assert sides() == ["Yes", "And in red?"]


@pytest.mark.django_db
def test_every_address_a_shop_writes_from_is_asked_for(fake: FakeGmail) -> None:
    for number in range(gmail._SENDERS_A_SEARCH + 1):
        fake.put(number + 1, ME, f"a@shop{number}.example", FIRST).at -= timedelta(days=1)
    last = gmail._SENDERS_A_SEARCH + 1
    # She answers from her own address, elsewhere than the shop's site.
    fake.put(last, "anne@people.example", ADDRESS, "Hello")
    fake.put(SIDE, "anne@people.example", ADDRESS, "Yes", subject="Re: Blue lamp")
    mailboxes.check(an_account())
    assert SideThread.objects.get().thread.external_id == str(last)


@pytest.mark.django_db
def test_an_account_connected_again_during_a_send_stops_it(fake: FakeGmail) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    mailboxes.check(an_account())
    thread = OutreachThread.objects.select_related("mailbox").get()
    mailboxes.connect_gmail(ADDRESS, PASSWORD)
    with pytest.raises(MailboxDown):
        mailboxes.refresh(thread)


@pytest.mark.django_db
def test_a_search_gmail_refuses_does_not_stop_the_rest(
    fake: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.put(THREAD, ME, SHOP, FIRST)
    mailbox = an_account()

    def refuses(*_: Any) -> None:
        raise gmail.GmailError("no")

    monkeypatch.setattr(gmail, "_find_replies", refuses)
    mailboxes.check(mailbox)
    mailbox.refresh_from_db()
    assert mailbox.last_checked_at is not None and mailbox.replies_searched_at is None

    # A dead connection does stop it, so that Connections says so in the end.
    with monkeypatch.context() as patched, gmail.Inbox(ADDRESS, PASSWORD) as inbox:
        answers = [inbox.look(), gmail.GmailError("no")]
        patched.setattr(inbox, "look", MagicMock(side_effect=answers))
        with pytest.raises(gmail.GmailError):
            gmail.take_in_new(mailbox, inbox)
    # A send is another matter: it waits.
    with pytest.raises(MailboxDown):
        mailboxes.refresh(OutreachThread.objects.get())


def test_long_threads_keep_their_references_in_one_line() -> None:
    emails = [OutreachMessage(external_id=f"<{n:03}{'x' * 60}@mail.example>") for n in range(40)]
    ids = gmail._references(emails, emails[-1]).split()
    assert len(" ".join(ids)) < 998
    assert (ids[0], ids[-2:]) == (
        emails[0].external_id,
        [one.external_id for one in emails[-2:]],
    )


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("I made a video ad of your Blue lamp. Like it?", "Blue lamp"),
        ('I made a video ad for your "Salt & Pepper Set"!', "Salt & Pepper Set"),
        ("I made a video ad of your 1.5 oz Candle\n\nJulian", "1.5 oz Candle"),
        ("A video ad of your Dr. Bronner Soap. Like it?", "Dr. Bronner Soap"),
        ("Want a video ad?", ""),
    ],
)
def test_the_product_is_read_from_the_first_email(text: str, name: str) -> None:
    assert gmail.product_name(text) == name
