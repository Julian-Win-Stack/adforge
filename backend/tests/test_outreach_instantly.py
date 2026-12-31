"""Instantly behind the outreach (ticket #2017): its emails become outreach messages, once,
however they reach us; a reply goes out in the same thread from the same inbox; and its key is
shown nowhere. Instantly is a local stand-in."""

import json
import logging
import re
import threading
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

from jobs.job_locks import try_one_at_a_time
from outreach import instantly, mailboxes, tasks
from outreach.errors import MailboxDown, NotSent
from outreach.models import EmailToRetry, OutreachMessage, OutreachThread
from outreach.shop_names import shop_domain, shop_name
from tests.conftest import signed_in_client

KEY = "the-instantly-key"
SHOP = "hello@bluelamps.example"
INBOX = "jo@sender.example"
REPLY_ID = "019b0000-0000-7000-8000-000000000002"
type Email = dict[str, Any]


def an_email(id: str, kind: int, minute: int, *, thread: str = "T1", **more: Any) -> Email:
    at = f"2026-12-20T10:{minute:02}:00.000Z"
    return {
        "id": id,
        "ue_type": kind,
        "thread_id": thread,
        "timestamp_created": at,
        "timestamp_email": at,
        "subject": "Blue lamp",
        "lead": SHOP,
        "eaccount": INBOX,
        "organization_id": "W1",
        "campaign_id": "C1",
        "from_address_email": SHOP if kind == 2 else INBOX,
        "from_address_json": [{"name": "Blue Lamps Support" if kind == 2 else "Julian"}],
        "body": {"text": f"words of {id}"},
        **more,
    }


class FakeInstantly:
    def __init__(self) -> None:
        self.emails = [an_email("first", 1, 0), an_email(REPLY_ID, 2, 5)]
        self.leads: list[dict[str, Any]] = [
            {
                "campaign": "C1",
                "company_domain": "bluelamps.example",
                "payload": {"email": SHOP, "Product": "Blue lamp"},
            }
        ]
        self.webhooks: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []
        self.reply: tuple[int, dict[str, Any]] = (200, an_email("sent", 3, 9))
        self.thread_calls_left = 1000
        self.broken: set[str] = set()
        self.whole: dict[str, Email] = {}
        self.limits: dict[str, Any] = {"al@sender.example": 30}

    def __call__(self, request: Request) -> Response:
        if request.headers.get("Authorization") != f"Bearer {KEY}":
            return self._json({"message": "Invalid API key"}, 401)
        path = request.path.removeprefix("/api/v2/")
        asked = request.get_json() if request.data else None
        args = request.args.to_dict()
        self.calls.append((request.method, path, args, asked))
        if (request.method, path) == ("POST", "emails/reply"):
            return self._json(self.reply[1], self.reply[0])
        if (request.method, path) == ("POST", "webhooks"):
            self.webhooks.append({"id": "new", "status": 1, **(asked or {})})
            return self._json({"id": "new"})
        if request.method == "DELETE":
            self.webhooks = [one for one in self.webhooks if path != f"webhooks/{one['id']}"]
            return self._json({})
        if path.startswith("accounts/"):
            email = path.removeprefix("accounts/")
            if email not in self.limits:
                return self._json({}, 404)
            if request.method == "PATCH":
                self.limits[email] = (asked or {})["daily_limit"]
            return self._json({"email": email, "daily_limit": self.limits[email]})
        if path == "leads/list":
            return self._json({"items": self.leads})
        if path.startswith("emails/"):
            email_id = path.removeprefix("emails/")
            found = [one for one in self.emails if one["id"] == email_id]
            if email_id in self.broken:
                return self._json({}, 500)
            # Read by itself, an email is always whole.
            return self._json(
                {**found[0], **self.whole.get(email_id, {})} if found else {}, 200 if found else 404
            )
        if path == "emails" and "search" in args:
            if self.thread_calls_left == 0:
                return self._json({}, 429)
            self.thread_calls_left -= 1
            thread = args["search"].removeprefix("thread:")
            found = [e for e in self.emails if e["thread_id"] == thread]
            return self._json({"items": found, "next_starting_after": "more"})
        lists = {
            "emails": self._sent_and_got(args)
            if "eaccount" in args
            else self._not_campaign(args.get("min_timestamp_created", "")),
            "accounts": [{"email": f"{n}@sender.example"} for n in range(3)],
            "campaigns": [{"name": "Pre-warmed"}],
            "webhooks": self.webhooks,
        }
        start = int(args.get("starting_after", 0))
        end = start + int(args["limit"])
        # Named on the last page too, as the real one does.
        items = lists[path][start:end]
        if "fields" in args:
            asked_for = args["fields"].split(",")
            items = [{k: v for k, v in one.items() if k in asked_for} for one in items]
        return self._json({"items": items, "next_starting_after": str(end)})

    def _sent_and_got(self, args: dict[str, str]) -> list[Email]:
        """All of one inbox, a campaign's emails too."""
        since = datetime.fromisoformat(args["min_timestamp_created"])
        return [
            one
            for one in self.emails
            if one["eaccount"] == args["eaccount"]
            and datetime.fromisoformat(one["timestamp_created"]) >= since
        ]

    def _not_campaign(self, since: str) -> list[Email]:
        found = [e for e in self.emails if e["ue_type"] != 1 and e["timestamp_created"] >= since]
        return sorted(found, key=lambda e: str(e["timestamp_created"]))

    @staticmethod
    def _json(answer: object, status: int = 200) -> Response:
        return Response(json.dumps(answer), status, content_type="application/json")


@pytest.fixture
def fake(settings: SettingsWrapper, httpserver: HTTPServer) -> FakeInstantly:
    fake = FakeInstantly()
    httpserver.expect_request(re.compile("/api/v2/.*")).respond_with_handler(fake)
    settings.INSTANTLY_URL = httpserver.url_for("").rstrip("/")
    settings.INSTANTLY_API_KEY = KEY
    return fake


@pytest.fixture(autouse=True)
def sortings(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The emails queued to be sorted, held here: sorting is test_automatic_reply.py's."""
    queued: list[int] = []
    monkeypatch.setattr(
        tasks.sort_and_answer, "apply_async", lambda args, **options: queued.append(*args)
    )
    return queued


def told(secret: str, email_id: str = REPLY_ID) -> int:
    """Instantly's call about a reply, by its answer's status."""
    return (
        Client()
        .post(
            instantly.WEBHOOK_PATH,
            {"event_type": "reply_received", "email_id": email_id, "lead_email": SHOP},
            content_type="application/json",
            headers={instantly.WEBHOOK_HEADER: secret},
        )
        .status_code
    )


def words() -> list[tuple[str, str, str]]:
    return list(OutreachMessage.objects.values_list("sender", "text", "pile"))


@pytest.mark.django_db
def test_a_reply_becomes_a_message_on_its_thread_once_by_check_and_by_push(
    fake: FakeInstantly,
) -> None:
    tasks.check_mailboxes()

    thread = OutreachThread.objects.get()
    assert (thread.shop_email, thread.shop_name, thread.website, thread.product_name) == (
        SHOP,
        "Blue Lamps",
        "bluelamps.example",
        "Blue lamp",
    )
    assert (thread.inbox, thread.subject) == (INBOX, "Blue lamp")
    assert thread.open_url == (
        "https://app.instantly.ai/app/unibox?thread_search=thread%3AT1&selected_wks=W1"
    )
    # Listing emails is held to 20 calls a minute: one for the list, one for the new thread.
    assert [path for _, path, _, _ in fake.calls].count("emails") == 2
    # Julian's first email is kept too, and nothing else is done with a reply that was there.
    kept = [("julian", "words of first", ""), ("shop", f"words of {REPLY_ID}", "not_sorted")]
    assert words() == kept
    assert (thread.auto_replied_at, thread.drafts.count()) == (None, 0)

    assert told(instantly._webhook_secret()) == 204
    tasks.check_mailboxes()
    assert words() == kept


@pytest.mark.django_db
def test_a_push_alone_takes_the_reply_in(fake: FakeInstantly, sortings: list[int]) -> None:
    assert told(instantly._webhook_secret()) == 204
    assert sortings == [OutreachMessage.objects.get(external_id=REPLY_ID).pk]
    assert [sender for sender, _, _ in words()] == ["julian", "shop"]


@pytest.mark.django_db
@pytest.mark.parametrize("secret", ["", "wrong", "caf\u00e9"])
def test_a_push_without_our_secret_is_refused(fake: FakeInstantly, secret: str) -> None:
    assert told(secret) == 403
    assert fake.calls == []


@pytest.mark.django_db
def test_later_emails_and_a_late_label_are_taken_in(fake: FakeInstantly) -> None:
    tasks.check_mailboxes()
    fake.emails[1]["ai_interest_value"] = -1
    fake.emails.append(
        an_email("mine", 3, 7, body={"html": "<div>Here is <a href='https://v.example'>it</a>"})
    )
    tasks.check_mailboxes()
    assert words()[2:] == [("julian", "Here is it (https://v.example)", "")]

    # The label of an email that is no longer the newest one still comes in.
    fake.emails[1]["ai_interest_value"] = 1
    tasks.check_mailboxes()
    assert OutreachMessage.objects.get(external_id=REPLY_ID).interest == 1


def a_reply_behind(fake: FakeInstantly) -> None:
    """A good reply in another thread, newer than the fake's own."""
    fake.emails.append(an_email("first-good", 1, 10, thread="T2"))
    fake.emails.append(an_email("good", 2, 11, thread="T2"))


@pytest.mark.django_db
@pytest.mark.parametrize(
    "wrong",
    [
        {"lead": "a" * 300 + "@example.com"},
        {"from_address_json": [None]},
        {"from_address_json": {"name": "Shop"}},
        {"body": "words"},
        {"thread_id": None},
        "broken",
    ],
)
def test_an_email_that_cant_be_kept_never_holds_up_the_ones_behind_it(
    fake: FakeInstantly, wrong: dict[str, Any] | str, caplog: pytest.LogCaptureFixture
) -> None:
    good = dict(fake.emails[1])
    if isinstance(wrong, str):
        fake.broken = {REPLY_ID}
    else:
        fake.emails[1].update(wrong)
    a_reply_behind(fake)
    tasks.check_mailboxes()

    assert [text for _, text, _ in words()] == ["words of first-good", "words of good"]
    assert EmailToRetry.objects.get().external_id == REPLY_ID
    assert REPLY_ID in caplog.text
    assert SHOP not in caplog.text
    before = len(fake.calls)
    tasks.check_mailboxes()
    assert [call[1] for call in fake.calls[before:]] == ["emails"]

    # Once it can be kept, the next try keeps it.
    fake.broken = set()
    fake.emails[1] = good
    tasks.retry_emails()
    assert OutreachMessage.objects.filter(external_id=REPLY_ID).exists()
    assert not EmailToRetry.objects.exists()


@pytest.mark.django_db
def test_a_nul_in_a_subject_is_dropped(fake: FakeInstantly) -> None:
    fake.emails[1]["subject"] = "Blue\x00 lamp"
    tasks.check_mailboxes()
    assert OutreachThread.objects.get().subject == "Blue lamp"


@pytest.mark.django_db
def test_an_email_cut_short_is_read_whole(fake: FakeInstantly) -> None:
    cut = {"body": {"text": "wor"}, "body_fallback_reason": "too_large"}
    fake.emails[0].update(cut)
    fake.whole["first"] = {"body": {"text": "all the words"}, "body_fallback_reason": None}
    fake.emails[1].update({"body": {}, "body_fallback_reason": "unavailable"})
    tasks.check_mailboxes()
    assert [text for _, text, _ in words()] == ["all the words", ""]

    OutreachMessage.objects.filter(external_id=REPLY_ID).update(
        pile="other", links_checked_at=timezone.now()
    )
    fake.whole[REPLY_ID] = {"body": {"text": "Yes please"}, "body_fallback_reason": None}
    tasks.retry_emails()
    assert [text for _, text, _ in words()] == ["all the words", "Yes please"]
    # Sorted, and looked through for links, on a part of it: both are done again.
    whole = OutreachMessage.objects.get(external_id=REPLY_ID)
    assert (whole.pile, whole.links_checked_at) == ("not_sorted", None)
    assert not EmailToRetry.objects.exists()


@pytest.mark.django_db
def test_julians_own_email_opens_no_thread_and_is_kept_once_the_shop_answers(
    fake: FakeInstantly,
) -> None:
    by_hand = an_email("by-hand", 3, 1, thread="T3", lead=None)
    fake.emails = [by_hand]
    tasks.check_mailboxes()
    assert not OutreachThread.objects.exists()

    fake.emails.append(an_email("answer", 2, 2, thread="T3", lead=None))
    tasks.check_mailboxes()
    assert OutreachThread.objects.get().shop_email == SHOP
    assert [text for _, text, _ in words()] == ["words of by-hand", "words of answer"]


@pytest.mark.django_db
def test_a_thread_read_again_has_all_its_emails_or_says_so(fake: FakeInstantly) -> None:
    tasks.check_mailboxes()
    thread = OutreachThread.objects.get()
    fake.emails[1]["ai_interest_value"] = -1
    fake.emails += [an_email("by-hand", 3, 7), an_email("later", 4, 8)]
    mailboxes.refresh(thread)
    kept = list(thread.messages.values_list("external_id", "interest"))
    assert kept == [("first", None), (REPLY_ID, -1), ("by-hand", None)]

    fake.emails.append(an_email("second", 2, 9))
    fake.broken = {"second"}
    with pytest.raises(MailboxDown):
        mailboxes.refresh(thread)


@pytest.mark.django_db
def test_a_scheduled_email_is_kept_once_it_is_sent(fake: FakeInstantly) -> None:
    fake.emails.append(an_email("planned", 4, 6))
    fake.emails.append(an_email("later", 2, 30))
    tasks.check_mailboxes()
    assert not OutreachMessage.objects.filter(external_id="planned").exists()
    fake.emails[2]["ue_type"] = 3
    tasks.retry_emails()
    assert OutreachMessage.objects.get(external_id="planned").sender == "julian"


@pytest.mark.django_db(transaction=True)
def test_one_check_at_a_time(fake: FakeInstantly) -> None:
    mailbox = mailboxes.instantly_mailbox()
    held = threading.Event()
    done = threading.Event()

    def another_worker() -> None:
        with try_one_at_a_time(tasks._CHECK_LOCK, str(mailbox.pk)):
            held.set()
            done.wait(10)
        connection.close()

    worker = threading.Thread(target=another_worker)
    worker.start()
    held.wait(10)
    tasks.check_mailboxes()
    done.set()
    worker.join()
    assert fake.calls == []


@pytest.mark.django_db
def test_a_push_we_cant_look_up_is_left_to_the_next_check(fake: FakeInstantly) -> None:
    assert told(instantly._webhook_secret(), "../accounts") == 204
    assert fake.calls == []


@pytest.mark.django_db
def test_a_check_cut_short_goes_on_where_it_stopped(fake: FakeInstantly) -> None:
    """The first check with many old replies: Instantly's limit stops it, none is lost."""
    fake.emails = [
        email
        for n in range(16)
        for email in (
            an_email(f"first-{n}", 1, n, thread=f"T{n}"),
            an_email(f"reply-{n}", 2, n + 20, thread=f"T{n}"),
        )
    ]
    fake.thread_calls_left = 4
    tasks.check_mailboxes()
    assert OutreachThread.objects.count() == 4
    assert mailboxes.instantly_mailbox().last_checked_at is None

    fake.thread_calls_left = 1000
    tasks.check_mailboxes()
    # Six new threads a check, to stay under the limit.
    assert OutreachThread.objects.count() == 10
    tasks.check_mailboxes()
    tasks.check_mailboxes()
    assert OutreachThread.objects.count() == 16
    assert OutreachMessage.objects.count() == 32
    assert mailboxes.instantly_mailbox().last_checked_at is not None


def a_thread(subject: str = "Blue lamp") -> OutreachThread:
    thread = OutreachThread.objects.create(
        mailbox=mailboxes.instantly_mailbox(),
        external_id="T1",
        shop_email=SHOP,
        inbox=INBOX,
        subject=subject,
    )
    for id, sender, pile, at in [
        ("old", "shop", "yes", "2026-12-20T10:00Z"),
        ("newest", "shop", "yes", "2026-12-20T11:00Z"),
        ("mine", "julian", "", "2026-12-20T12:00Z"),
    ]:
        thread.messages.create(external_id=id, sender=sender, pile=pile, at=at)
    return thread


@pytest.mark.django_db
def test_a_reply_goes_out_in_the_same_thread_from_the_same_inbox(fake: FakeInstantly) -> None:
    thread = a_thread()
    sent = mailboxes.reply(thread, "Hi,\n\nA <b> & https://a.example")

    # Answers the shop's newest email, never Julian's own: that one would go to himself.
    assert fake.calls == [
        (
            "POST",
            "emails/reply",
            {},
            {
                "reply_to_uuid": "newest",
                "eaccount": INBOX,
                "subject": "Re: Blue lamp",
                "body": {
                    "text": "Hi,\n\nA <b> & https://a.example",
                    "html": "Hi,<br/><br/>A &lt;b&gt; &amp; "
                    '<a href="https://a.example">https://a.example</a>',
                },
            },
        )
    ]
    assert (sent.sender, sent.external_id, sent.pile) == ("julian", "sent", "")

    # Or the one it is told to answer.
    mailboxes.reply(thread, "Hi", to=thread.messages.get(external_id="old"))
    assert fake.calls[-1][3]["reply_to_uuid"] == "old"


@pytest.mark.parametrize(
    ("text", "html"),
    [
        (
            "Here:\nhttps://a.example/watch/x-Y_\n\nBye",
            'Here:<br/><a href="https://a.example/watch/x-Y_">https://a.example/watch/x-Y_</a>'
            "<br/><br/>Bye",
        ),
        (
            "See https://a.example/p?a=1&b=2. Or (http://b.example/), it's new!",
            'See <a href="https://a.example/p?a=1&amp;b=2">https://a.example/p?a=1&amp;b=2</a>. '
            'Or (<a href="http://b.example/">http://b.example/</a>), it&#x27;s new!',
        ),
        (
            "https://a.example/watch/x—tell me",
            '<a href="https://a.example/watch/x">https://a.example/watch/x</a>—tell me',
        ),
        (
            "https://a.example/men's-shoes",
            '<a href="https://a.example/men&#x27;s-shoes">https://a.example/men&#x27;s-shoes</a>',
        ),
        (
            "https://a.example/1,https://a.example/2",
            '<a href="https://a.example/1">https://a.example/1</a>,'
            '<a href="https://a.example/2">https://a.example/2</a>',
        ),
        ("Worn.com <a href='x'>", "Worn.com &lt;a href=&#x27;x&#x27;&gt;"),
    ],
)
def test_a_link_in_a_reply_can_be_clicked_and_no_word_changes(text: str, html: str) -> None:
    assert instantly.email_html(text) == html
    # Read back from Instantly, it is what was sent.
    assert instantly.email_text({"html": html}) == text


@pytest.mark.django_db
def test_what_an_inbox_sent_counts_a_campaigns_emails_and_no_other_inbox(
    fake: FakeInstantly,
) -> None:
    other = an_email("other", 3, 8, eaccount="al@sender.example")
    fake.emails = [
        *(an_email(f"campaign-{n}", 1, 5, thread=f"C{n}") for n in range(120)),
        an_email("early", 1, 1),
        an_email("got", 2, 6),
        an_email("by hand", 3, 7),
        other,
    ]
    since = datetime(2026, 12, 20, 10, 2, tzinfo=UTC)
    assert mailboxes.sent_since(a_thread(), since) == (121, 1)
    # For all inboxes at once.
    assert instantly.sent_beside_campaigns(since) == {
        an_email("x", 3, 1)["eaccount"]: 1,
        "al@sender.example": 1,
    }


def test_an_inboxs_limit_for_its_campaigns_is_read_and_changed(fake: FakeInstantly) -> None:
    assert instantly.campaign_limit("al@sender.example") == 30
    instantly.set_campaign_limit("al@sender.example", 23)
    assert instantly.campaign_limit("al@sender.example") == 23
    instantly.set_campaign_limit("al@sender.example", None)
    assert instantly.campaign_limit("al@sender.example") is None
    with pytest.raises(instantly.Gone):
        instantly.campaign_limit("else@sender.example")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("answer", "may_have_gone"),
    [
        ((400, {"message": "no"}), False),
        ((400, {"send_outcome_unknown": True}), True),
        ((502, {}), True),
        ((200, {}), True),
    ],
)
def test_a_failed_reply_says_if_it_may_have_gone(
    fake: FakeInstantly, answer: tuple[int, dict[str, Any]], may_have_gone: bool
) -> None:
    fake.reply = answer
    thread = a_thread()
    with pytest.raises(NotSent) as failed:
        mailboxes.reply(thread, "Hi")
    assert failed.value.may_have_gone is may_have_gone
    assert len(fake.calls) == 1
    assert thread.messages.count() == 3


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error", "may_have_gone"),
    [(httpx.ReadTimeout, True), (httpx.RemoteProtocolError, True), (httpx.ConnectError, False)],
)
def test_a_reply_that_got_no_answer_may_have_gone(
    monkeypatch: pytest.MonkeyPatch, error: type[httpx.HTTPError], may_have_gone: bool
) -> None:
    """The mark that keeps a caller from sending it twice."""
    tries = []

    def no_answer(*args: object, **kwargs: object) -> None:
        tries.append(args)
        raise error("no answer")

    monkeypatch.setattr(instantly, "_call", no_answer)
    with pytest.raises(NotSent) as failed:
        mailboxes.reply(a_thread(), "Hi")
    assert failed.value.may_have_gone is may_have_gone
    assert len(tries) == 1


@pytest.mark.django_db
def test_a_thread_with_no_email_of_the_shops_is_not_answered(fake: FakeInstantly) -> None:
    thread = a_thread()
    thread.messages.filter(sender="shop").delete()
    with pytest.raises(NotSent) as failed:
        mailboxes.reply(thread, "Hi")
    assert failed.value.may_have_gone is False
    assert fake.calls == []


@pytest.mark.django_db
def test_a_stopped_webhook_is_made_anew_and_others_are_left_alone(
    fake: FakeInstantly, settings: SettingsWrapper
) -> None:
    settings.PUBLIC_APP_URL = "http://localhost:5173"
    tasks.keep_instantly_telling_us()
    assert fake.webhooks == []

    settings.PUBLIC_APP_URL = "https://app.example"
    ours = "https://app.example" + instantly.WEBHOOK_PATH
    fake.webhooks = [
        {"id": "other", "status": -1, "target_hook_url": "https://test.example/x"},
        {"id": "stopped", "status": -1, "target_hook_url": ours},
    ]
    tasks.keep_instantly_telling_us()
    assert [hook["id"] for hook in fake.webhooks] == ["other", "new"]
    assert fake.webhooks[1]["event_type"] == "reply_received"
    assert fake.webhooks[1]["target_hook_url"] == ours
    assert told(fake.webhooks[1]["headers"][instantly.WEBHOOK_HEADER]) == 204

    before = len(fake.calls)
    tasks.keep_instantly_telling_us()
    assert [call[:2] for call in fake.calls[before:]] == [("GET", "webhooks")]


@pytest.mark.django_db
def test_connections_shows_instantly_to_staff_only(fake: FakeInstantly) -> None:
    tasks.check_mailboxes()
    path = "/api/outreach/connections/"
    staff = signed_in_client(User.objects.create_user("staff@example.com", is_staff=True))
    shown = staff.get(path).json()["instantly"]
    assert shown.pop("last_checked_at") is not None
    assert shown == {
        "connected": True,
        "problem": "",
        "inboxes": 3,
        "campaigns": ["Pre-warmed"],
        "threads": 1,
    }

    shop = signed_in_client(User.objects.create_user("shop@example.com"))
    assert shop.get(path).status_code == 403
    assert Client().get(path).status_code == 401


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "url", "problem"),
    [
        ("", None, "The server has no Instantly key yet."),
        ("a-secret-key", None, "Instantly refused the key on the server. Put a new one there."),
        (
            "a-secret-key",
            "http://127.0.0.1:1",
            "Instantly isn't answering right now. AdForge keeps trying.",
        ),
    ],
)
def test_not_connected_says_why_and_never_shows_the_key(
    fake: FakeInstantly,
    settings: SettingsWrapper,
    caplog: pytest.LogCaptureFixture,
    key: str,
    url: str | None,
    problem: str,
) -> None:
    settings.INSTANTLY_API_KEY = key
    settings.INSTANTLY_URL = url or settings.INSTANTLY_URL
    caplog.set_level(logging.DEBUG)
    staff = signed_in_client(User.objects.create_user("staff@example.com", is_staff=True))
    answer = staff.get("/api/outreach/connections/")
    assert answer.json()["instantly"]["connected"] is False
    assert answer.json()["instantly"]["problem"] == problem

    tasks.check_mailboxes()
    tasks.take_in_instantly_email(REPLY_ID)
    with pytest.raises(NotSent) as failed:
        mailboxes.reply(a_thread(), "Hi")
    if key:
        assert key not in answer.content.decode() + caplog.text + str(failed.value)


@pytest.mark.parametrize(
    ("sender", "email", "website", "name"),
    [
        (
            "Lois from Two red kites",
            "a@tworedkites.example",
            "tworedkites.example",
            "Two red kites",
        ),
        ("Blue & Dennis", "a@blueanddennis.example", "blueanddennis.example", "Blue & Dennis"),
        ("Sam Smith", "sam@warm-kettles.example", "warm-kettles.example", "Warm Kettles"),
        ("Shop Support", "a@shoporbello.example", "shoporbello.example", "Shoporbello"),
        ("", "a@orbello.example", "orbello.example", "Orbello"),
        ("Jo — Blue Lamps", "jo@bluelamps.example", "bluelamps.example", "Blue Lamps"),
        ("Kite Boutique", "kites@gmail.com", "", "Kite Boutique"),
    ],
)
def test_a_shop_is_called_by_its_name(sender: str, email: str, website: str, name: str) -> None:
    assert shop_name(sender, email, website) == name


def test_a_public_mail_service_is_never_a_shops_website() -> None:
    assert shop_domain("bluelamps@Gmail.com") == ""
    assert shop_domain("BlueLamps.example") == "bluelamps.example"


def test_a_html_email_keeps_its_lines_and_its_links() -> None:
    html = """<!DOCTYPE html><html><head><title>Re: Lamp</title><style>p {}</style></head><body>
    <!--[if mso]><p>OFFICE</p><![endif]-->
    <div>Hi,</div><div><br></div><div>Here  is
    the <b>video</b>:</div><p><a href="https://v.example/1">Watch</a><br>Bye</p></body></html>"""
    assert instantly.email_text({"html": html}) == (
        "Hi,\n\nHere is the video:\nWatch (https://v.example/1)\nBye"
    )
