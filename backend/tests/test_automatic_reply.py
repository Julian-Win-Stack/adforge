"""Sorting shops' replies and the automatic reply (ticket #2019): what a clear yes gets, every
rule that stops it, and moving a reply to another pile. The mailbox and the model are fakes."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper
from rest_framework.test import APIClient

from activity import timeline
from gateway.fake import FakeModel
from jobs.product_page_finder import FoundProduct
from outreach import automatic_reply, mailboxes, shop_links, sorting, tasks
from outreach.errors import MailboxDown, NotSent
from outreach.models import (
    EmailToRetry,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
    WritingRules,
)

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

Pile = OutreachThread.Pile
SHOP = "hello@copperline.example"
NOW = timezone.now()


class FakeMail:
    """A mailbox that keeps what is sent through it."""

    def __init__(self) -> None:
        self.sent: list[tuple[OutreachThread, str]] = []
        self.fails: Exception | None = None
        self.on_refresh: Callable[[], object] = lambda: None

    def check(self, mailbox: Mailbox) -> None: ...

    def refresh(self, thread: OutreachThread) -> None:
        self.on_refresh()

    def reply(self, thread: OutreachThread, text: str) -> OutreachMessage:
        if self.fails:
            raise self.fails
        self.sent.append((thread, text))
        return thread.messages.create(external_id="sent", sender="julian", text=text, at=NOW)


@pytest.fixture(autouse=True)
def mail(monkeypatch: pytest.MonkeyPatch, settings: SettingsWrapper) -> FakeMail:
    settings.PUBLIC_APP_URL = "https://app.example"
    settings.INSTANTLY_API_KEY = ""
    fake = FakeMail()
    monkeypatch.setitem(mailboxes._MAIL, Mailbox.Kind.INSTANTLY, fake)
    OutreachSettings.objects.update_or_create(
        pk=1, defaults={"automatic_reply_on_since": NOW - timedelta(days=1)}
    )
    return fake


@pytest.fixture(autouse=True)
def searches(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The links whose product search was queued: held here, never run."""
    queued: list[int] = []
    monkeypatch.setattr(tasks.find_shop_link_product, "delay", queued.append)
    return queued


def a_thread(id: str = "T1", **more: Any) -> OutreachThread:
    facts = {"shop_name": "Copperline", "product_name": "Copper Chain Bracelet"}
    thread = OutreachThread.objects.create(
        mailbox=mailboxes.instantly_mailbox(),
        external_id=id,
        **{"shop_email": SHOP, "inbox": "jo@sender.example", **facts, **more},
    )
    thread.messages.create(
        external_id="first", sender="julian", text="Reply yes", at=NOW - timedelta(hours=9)
    )
    return thread


def a_reply(thread: OutreachThread, id: str = "reply", **more: Any) -> OutreachMessage:
    facts = {"text": "Yes please", "pile": Pile.NOT_SORTED, "at": NOW - timedelta(minutes=9)}
    return thread.messages.create(external_id=id, sender="shop", **{**facts, **more})


def a_yes_due(thread: OutreachThread, **more: Any) -> OutreachMessage:
    return a_reply(thread, **{"pile": Pile.YES, "answer_due_since": NOW, **more})


def staff() -> APIClient:
    return signed_in_client(User.objects.create_user("staff@example.com", is_staff=True))


def test_a_clear_yes_gets_the_approved_words_before_its_product_is_found(
    mail: FakeMail,
    searches: list[int],
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    thread = a_thread(website="copperline.example")
    reply = a_reply(thread)
    fake_model.respond(sorting.PURPOSE, {"pile": "yes"})
    tasks.sort_and_answer(reply.pk)

    link = ShopLink.objects.get(thread=thread)
    assert mail.sent == [
        (
            thread,
            "Hi,\n\nThank you. I'll send your video here in this thread.\n\n"
            "If you don't want to wait, you can make one yourself right now, free: "
            f"https://app.example/start/{link.token}\n\n"
            "Your Copper Chain Bracelet is already filled in. One tap and it makes the ad for "
            "you.\n\nJulian",
        )
    ]
    row = timeline.not_started(timeline.recorded_from())[0]
    assert next(step["at"] for step in row["steps"] if step["key"] == "link_sent")
    assert row["shop"]["thread"]["reply"] == {"id": reply.pk, "pile": "yes"}
    # The search is only waiting its turn: the reply is already out.
    assert (searches, link.product_search) == ([link.pk], "looking")

    found = FoundProduct("https://copperline.example/products/chain", "Copper Chain", "")
    monkeypatch.setattr(shop_links, "find_product_page", lambda **asked: found)
    tasks.find_shop_link_product(link.pk)
    link.refresh_from_db()
    assert (link.product_page, link.product_search) == (found.link, "found")

    # Handed out twice, or said again: still one email.
    tasks.sort_and_answer(reply.pk)
    fake_model.respond(sorting.PURPOSE, {"pile": "yes"})
    again = a_reply(thread, "again", at=NOW)
    tasks.sort_and_answer(again.pk)
    again.refresh_from_db()
    assert (len(mail.sent), again.pile) == (1, "other")


def test_nothing_found_is_saved_and_a_pasted_product_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = shop_links.for_thread(a_thread())
    monkeypatch.setattr(shop_links, "find_product_page", lambda **asked: None)
    shop_links.find_product(link)
    link.refresh_from_db()
    assert link.product_search == "not_found"

    ShopLink.objects.update(product_page="https://pasted.example", product_search="found")
    shop_links.find_product(link)  # Began before the shop pasted its own.
    link.refresh_from_db()
    assert (link.product_page, link.product_search) == ("https://pasted.example", "found")


def _switch_off(message: OutreachMessage) -> None:
    OutreachSettings.objects.update(automatic_reply_on_since=None)


def _switched_on_after(message: OutreachMessage) -> None:
    OutreachSettings.objects.update(automatic_reply_on_since=NOW)


def _not_interested(message: OutreachMessage) -> None:
    OutreachMessage.objects.filter(pk=message.pk).update(interest=-1)


def _never_write(message: OutreachMessage) -> None:
    OutreachThread.objects.update(never_write=True)


def _no_in_another_thread(message: OutreachMessage) -> None:
    a_thread("T2", shop_email=SHOP.upper(), never_write=True)


def _replied_before(message: OutreachMessage) -> None:
    OutreachThread.objects.update(auto_replied_at=NOW - timedelta(days=2))


def _replied_in_another_thread(message: OutreachMessage) -> None:
    a_thread("T2", auto_replied_at=NOW - timedelta(days=2))


def _julian_wrote_again(message: OutreachMessage) -> None:
    message.thread.messages.create(external_id="mine", sender="julian", at=NOW)


def _shop_wrote_a_question_since(message: OutreachMessage) -> None:
    a_reply(message.thread, "newer", pile=Pile.OTHER, at=NOW)


def _product_not_known(message: OutreachMessage) -> None:
    OutreachThread.objects.update(product_name="")


def _cut_short(message: OutreachMessage) -> None:
    EmailToRetry.objects.create(mailbox=message.thread.mailbox, external_id=message.external_id)


def _link_switched_off(message: OutreachMessage) -> None:
    link = shop_links.for_thread(message.thread)
    ShopLink.objects.filter(pk=link.pk).update(switched_off_at=NOW)


@pytest.mark.parametrize(
    ("change", "pile"),
    [
        (_switch_off, "yes"),
        (_switched_on_after, "yes"),
        (_never_write, "yes"),
        (_no_in_another_thread, "yes"),
        (_not_interested, "other"),
        (_replied_before, "other"),
        (_replied_in_another_thread, "other"),
        (_julian_wrote_again, "other"),
        (_shop_wrote_a_question_since, "other"),
        (_product_not_known, "other"),
        (_link_switched_off, "other"),
        (_cut_short, "other"),
    ],
)
@pytest.mark.parametrize("known_only_after_reading_again", [False, True])
def test_a_rule_that_does_not_hold_stops_the_reply(
    mail: FakeMail,
    change: Callable[[OutreachMessage], None],
    pile: str,
    known_only_after_reading_again: bool,
) -> None:
    message = a_yes_due(a_thread())
    if known_only_after_reading_again:
        mail.on_refresh = lambda: change(message)
    else:
        change(message)

    assert automatic_reply.answer(message.pk) is None
    message.refresh_from_db()
    assert (mail.sent, message.pile, message.answer_due_since) == ([], pile, None)


def test_a_failed_sorting_is_anything_else_and_sends_nothing(
    mail: FakeMail, fake_model: FakeModel
) -> None:
    reply = a_reply(a_thread())
    fake_model.respond(sorting.PURPOSE, RuntimeError("down"))
    tasks.sort_and_answer(reply.pk)
    reply.refresh_from_db()
    assert (reply.pile, reply.thread.pile, mail.sent) == ("other", "other", [])


def test_a_no_marks_the_thread_and_a_later_yes_is_not_answered(
    mail: FakeMail, fake_model: FakeModel
) -> None:
    thread = a_thread()
    for id, pile in [("no", "no"), ("then-yes", "yes")]:
        fake_model.respond(sorting.PURPOSE, {"pile": pile})
        tasks.sort_and_answer(a_reply(thread, id).pk)
    thread.refresh_from_db()
    assert (thread.never_write, mail.sent) == (True, [])


def test_a_newer_email_not_sorted_yet_is_waited_for(mail: FakeMail) -> None:
    message = a_yes_due(a_thread())
    newer = a_reply(message.thread, "newer", at=NOW)
    assert automatic_reply.answer(message.pk) is None
    sorting.move(newer, Pile.MACHINE)
    assert automatic_reply.answer(message.pk) is not None
    assert len(mail.sent) == 1


@pytest.mark.parametrize("reading", [True, False])
def test_a_reply_that_cannot_go_now_is_tried_again_for_an_hour(
    mail: FakeMail, reading: bool
) -> None:
    def down() -> None:
        raise MailboxDown("no answer")

    message = a_yes_due(a_thread())
    if reading:
        mail.on_refresh = down
    else:
        mail.fails = NotSent("no answer", may_have_gone=False)
    assert automatic_reply.answer(message.pk) is None
    # Nobody got a link, so none is shown as sent.
    assert not ShopLink.objects.exists()
    assert list(automatic_reply.due()) == [message]

    OutreachMessage.objects.update(answer_due_since=timezone.now() - timedelta(hours=2))
    assert automatic_reply.answer(message.pk) is None
    message.refresh_from_db()
    assert (message.pile, message.answer_due_since) == ("other", None)


def test_a_reply_that_may_have_gone_is_never_sent_again(mail: FakeMail) -> None:
    message = a_yes_due(a_thread())
    mail.fails = NotSent("no answer", may_have_gone=True)
    assert automatic_reply.answer(message.pk) == ShopLink.objects.get()

    # As a worker leaves it that was stopped while it sent.
    mail.fails = None
    OutreachMessage.objects.filter(pk=message.pk).update(answer_due_since=NOW)
    assert automatic_reply.answer(message.pk) == ShopLink.objects.get()
    assert (mail.sent, automatic_reply.due().count()) == ([], 0)


def test_a_check_queues_what_still_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    queued: list[int] = []
    monkeypatch.setattr(
        tasks.sort_and_answer, "apply_async", lambda args, **options: queued.append(*args)
    )
    thread = a_thread()
    waiting = [
        a_reply(thread, "old", at=NOW - timedelta(hours=5)),
        a_reply(thread, "new"),
        a_yes_due(thread, id="yes"),
    ]
    a_reply(thread, "done", pile=Pile.YES)
    tasks.check_mailboxes()
    assert queued == [waiting[1].pk, waiting[0].pk, waiting[2].pk]


def test_an_email_cut_short_is_sorted_once_whole_or_after_an_hour() -> None:
    reply = a_reply(a_thread())
    _cut_short(reply)
    assert not sorting.waiting().exists()
    EmailToRetry.objects.update(since=NOW - timedelta(hours=2))
    assert sorting.waiting().get() == reply


def test_staff_move_a_reply_and_nothing_is_sent(mail: FakeMail) -> None:
    thread = a_thread(never_write=True)
    reply = a_reply(thread, pile=Pile.NO)
    a_reply(thread, "ticket", pile=Pile.MACHINE, at=NOW)
    address = f"/api/outreach/messages/{reply.pk}/pile/"
    client = staff()

    assert client.post(address, {"pile": "yes"}, format="json").status_code == 204
    thread.refresh_from_db()
    # Shown by the shop's own words, not by the machine reply that came after them.
    assert (thread.pile, thread.never_write) == ("yes", False)
    assert (mail.sent, automatic_reply.due().count()) == ([], 0)

    assert client.post(address, {"pile": "no"}, format="json").status_code == 204
    thread.refresh_from_db()
    assert (thread.pile, thread.never_write) == ("no", True)
    assert client.post(address, {"pile": "not_sorted"}, format="json").status_code == 400
    shop = signed_in_client(User.objects.create_user("shop@example.com"))
    assert shop.post(address, {"pile": "yes"}, format="json").status_code == 403


def test_saving_the_words_changes_the_next_reply_at_once(mail: FakeMail) -> None:
    client = staff()
    address = "/api/outreach/writing/"
    boxes = {"automatic_reply": "Here: [Their link] for [product]", "follow_up": "Short."}
    saved = client.put(address, {"boxes": boxes}, format="json")
    assert saved.status_code == 200
    assert saved.json()["boxes"] | boxes == saved.json()["boxes"]

    refused = client.put(
        address, {"boxes": {"follow_up": "Longer.", "automatic_reply": "Hi"}}, format="json"
    )
    assert refused.status_code == 400
    assert "link is missing" in refused.json()["detail"]
    assert WritingRules.objects.get(kind="follow_up").text == "Short."  # All or none.

    link = automatic_reply.answer(a_yes_due(a_thread()).pk)
    assert link is not None
    assert (
        mail.sent[0][1] == f"Here: https://app.example/start/{link.token} for Copper Chain Bracelet"
    )
    shop = signed_in_client(User.objects.create_user("shop@example.com"))
    assert shop.get(address).status_code == 403


def test_the_switch_keeps_its_value_when_migrations_run_again() -> None:
    OutreachSettings.objects.all().delete()
    client = staff()
    assert client.get("/api/outreach/writing/").json()["automatic_reply_on"] is False
    for on in (True, False, True):
        assert client.post("/api/outreach/automatic-reply/", {"on": on}, format="json").data == {
            "on": on
        }
    since = OutreachSettings.current().automatic_reply_on_since

    # Pressed again, it doesn't start over, which would leave out the replies since.
    client.post("/api/outreach/automatic-reply/", {"on": True}, format="json")
    call_command("migrate", verbosity=0)
    assert OutreachSettings.current().automatic_reply_on_since == since is not None
