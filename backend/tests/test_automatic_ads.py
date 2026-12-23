"""The ad AdForge makes by itself for a shop that wants its video (ADR 0058): when it starts,
every rule that stops it, answering its chat, and its rows on To send. The mailbox, the model
and the product search are fakes."""

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from activity import touches
from chat import messages, notes
from chat.models import Message, Session, StaffNote, StaffStatus
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import notices, page, product_page_finder
from jobs.models import PlanCard, Product
from jobs.product_page_finder import FoundProduct
from outreach import automatic_ads, chats, drafts, shop_links, silence, sorting, tasks
from outreach.models import (
    AutomaticAd,
    Draft,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
)

from .conftest import READABLE, signed_in_client
from .test_automatic_reply import FakeMail, a_reply, a_thread, mail, searches
from .test_plan_card import CARD
from .test_to_send import a_chat, finish, rows

__all__ = ["mail", "searches"]  # Fixtures.

pytestmark = pytest.mark.django_db

Pile = OutreachThread.Pile
SITE = "copperline.example"
PAGE = f"https://{SITE}/products/chain"
NOW = timezone.now()
MINUTE = timedelta(minutes=1)


@pytest.fixture
def julian() -> User:
    return User.objects.create_user("julian@adforge.test", is_staff=True)


@pytest.fixture
def client(julian: User) -> APIClient:
    return signed_in_client(julian)


@pytest.fixture(autouse=True)
def switched_on(mail: FakeMail, julian: User) -> None:
    cache.clear()
    OutreachSettings.objects.update(
        automatic_ads_on_since=NOW - timedelta(days=1), automatic_ads_by=julian
    )


def wants(thread: OutreachThread, **more: Any) -> OutreachMessage:
    """The shop said 12 minutes ago that it wants its video."""
    due = {"pile": Pile.YES, "at": NOW - 12 * MINUTE, "ad_due_since": NOW - 11 * MINUTE}
    return a_reply(thread, **{**due, **more})


def a_shop(product: str = PAGE, **more: Any) -> OutreachThread:
    """A shop whose ten minutes are over, with its product found."""
    thread = a_thread(**{"website": SITE, **more})
    wants(thread)
    link = shop_links.for_thread(thread, sent=False)
    ShopLink.objects.filter(pk=link.pk).update(
        product_page=product, product_search="found" if product else "not_found"
    )
    return thread


def an_ad(**more: Any) -> AutomaticAd:
    a_shop()
    automatic_ads.start_due()
    AutomaticAd.objects.update(**more)
    return AutomaticAd.objects.select_related("session").get()


def its_chat(ad: AutomaticAd) -> Session:
    assert ad.session is not None
    return ad.session


def looked_after(ad: AutomaticAd) -> AutomaticAd:
    automatic_ads.look_after(ad.pk)
    ad.refresh_from_db()
    return ad


def still_due() -> bool:
    return automatic_ads.due().exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_shop_that_wants_its_video_gets_an_ad_that_waits_on_to_send(
    client: APIClient,
    julian: User,
    mail: FakeMail,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (notes.READY_TO_SEND, notes.ALREADY_SENT):
        StaffStatus.objects.get_or_create(name=name, defaults={"position": 9})
    found = FoundProduct(product_page_url, "Copper Chain", "")
    monkeypatch.setattr(shop_links, "find_product_page", lambda **asked: found)
    thread = a_thread(website=SITE)
    question = a_reply(thread, text="I'm interested. Is it a test of your tool?")
    fake_model.respond(sorting.PURPOSE, {"pile": "other", "wants_video": True})
    fake_model.answer_unscripted("write_shop_email", lambda _: {"email": "Hi, it is.\n\nJulian"})
    tasks.sort_and_answer(question.pk)
    tasks.make_ads_by_itself()
    assert (mail.sent, AutomaticAd.objects.count()) == ([], 0)

    OutreachMessage.objects.filter(pk=question.pk).update(ad_due_since=NOW - 11 * MINUTE)
    tasks.make_ads_by_itself()  # Has the product searched for.
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                ("read_page", {"link": product_page_url, "target_seconds": None, "why": "Start."})
            ]
        ),
        turn(calls=[("show_plan_card", {**CARD, "why": "The page is read."})]),
    )
    tasks.make_ads_by_itself()
    session = its_chat(AutomaticAd.objects.get())
    first = session.messages.filter(role="user").first()
    assert first is not None and first.text == f"{product_page_url}\n\n{automatic_ads.ASK}"
    assert (session.owner, session.name) == (julian, "Copperline")
    assert session.folder is not None
    assert (session.folder.name, session.folder.parent) == (
        f"{silence.day(session.created_at)} ads",
        None,
    )
    [made] = [row for row in rows(client) if row["kind"] == "being_made"]
    assert made["chats"][0]["session"] == str(session.pk)

    # The Ideas card gets the agent's own pick, and a typed question the same words each time.
    fake_model.respond("produce", turn(says="Gold or silver?"))
    tasks.make_ads_by_itself()
    assert not PlanCard.objects.filter(session=session, answered_at=None).exists()
    monkeypatch.setattr(automatic_ads, "ANSWERS_AFTER", timedelta(0))
    fake_model.respond("produce", turn(says="Gold it is."))
    tasks.make_ads_by_itself()
    assert answers(session) == 1

    finish(session, 1)
    tasks.make_ads_by_itself()
    assert notes.ready_sessions().get() == session
    [ready] = [row for row in rows(client) if row["kind"] == "video_ready"]
    assert ready["chats"][0]["session"] == str(session.pk)
    assert not [row for row in rows(client) if row["kind"] in ("being_made", "needs_you")]
    assert mail.sent == []


# --- Which shops ---


@pytest.mark.parametrize(
    ("pile", "wants_video", "due"),
    [
        ("yes", True, True),
        ("yes", False, True),
        ("other", True, True),
        ("other", False, False),
        ("no", True, False),
        ("machine", True, False),
    ],
)
def test_who_wants_the_video(
    fake_model: FakeModel, pile: str, wants_video: bool, due: bool
) -> None:
    reply = a_reply(a_thread())
    fake_model.respond(sorting.PURPOSE, {"pile": pile, "wants_video": wants_video})
    sorting.sort(reply)
    assert still_due() is due


def test_a_reply_that_could_not_be_sorted_gets_no_ad(fake_model: FakeModel) -> None:
    reply = a_reply(a_thread())
    fake_model.respond(sorting.PURPOSE, RuntimeError("down"))
    sorting.sort(reply)
    assert not still_due()


def test_moving_a_reply_ends_a_due_ad_only_as_a_no_or_a_machines() -> None:
    reply = wants(a_thread())
    sorting.move(reply, Pile.OTHER)
    assert still_due()
    sorting.move(reply, Pile.NO)
    assert not still_due()
    sorting.move(reply, Pile.YES)
    assert not still_due()


# --- The rules ---


def _off(thread: OutreachThread) -> None:
    OutreachSettings.objects.update(automatic_ads_on_since=None)


def _on_again(thread: OutreachThread) -> None:
    OutreachSettings.objects.update(automatic_ads_on_since=NOW)


def _maker_left(thread: OutreachThread) -> None:
    User.objects.update(is_active=False)


def _said_no(thread: OutreachThread) -> None:
    a_thread("T2", shop_email=thread.shop_email.upper(), never_write=True)


def _wrote_something_else(thread: OutreachThread) -> None:
    a_reply(thread, "newer", at=NOW, pile=Pile.OTHER, text="Please hold off")


def _link_started(thread: OutreachThread) -> None:
    ShopLink.objects.update(started_at=NOW)


def _account(thread: OutreachThread) -> None:
    User.objects.create_user("someone", email=thread.shop_email.upper())


def _account_with_a_chat_on_its_site(thread: OutreachThread) -> None:
    owner = User.objects.create_user("other@inbox.example")
    a_chat(name="Mine", owner=owner, page=f"https://www.{SITE}/products/ring")


def _video_emailed(thread: OutreachThread) -> None:
    text = "Here it is: https://app.example/watch/abc"
    thread.messages.create(external_id="video", sender="julian", text=text, at=NOW)


def _staff_chat_on_its_site(thread: OutreachThread) -> None:
    a_chat("Fixing", name="By hand", page=f"https://{SITE}/products/ring")


def _staff_chat_picked_for_it(thread: OutreachThread) -> None:
    chats.pick_shop(a_chat("Already sent", name="By hand"), thread)


def _had_one(thread: OutreachThread) -> None:
    AutomaticAd.objects.create(thread=thread, shop_email=thread.shop_email, finished_at=NOW)


def _had_one_at_another_address(thread: OutreachThread) -> None:
    other = a_thread("T2", shop_email="owner@inbox.example", website=f"www.{SITE}")
    AutomaticAd.objects.create(thread=other, shop_email=other.shop_email, finished_at=NOW)


@pytest.mark.parametrize(
    "rule",
    [
        _off,
        _on_again,
        _maker_left,
        _said_no,
        _wrote_something_else,
        _link_started,
        _account,
        _account_with_a_chat_on_its_site,
        _video_emailed,
        _staff_chat_on_its_site,
        _staff_chat_picked_for_it,
        _had_one,
        _had_one_at_another_address,
    ],
)
def test_a_rule_lets_the_shop_go_for_good(rule: Callable[[OutreachThread], None]) -> None:
    rule(a_shop())
    before = AutomaticAd.objects.count()
    automatic_ads.start_due()
    assert (AutomaticAd.objects.count(), still_due()) == (before, False)


def _unsorted_email(thread: OutreachThread) -> None:
    a_reply(thread, "newer", at=NOW)


def _reply_still_due(thread: OutreachThread) -> None:
    OutreachMessage.objects.filter(sender="shop").update(answer_due_since=NOW)


def _replied_a_moment_ago(thread: OutreachThread) -> None:
    OutreachThread.objects.update(auto_replied_at=timezone.now())


def _sorted_a_moment_ago(thread: OutreachThread) -> None:
    OutreachMessage.objects.filter(sender="shop").update(ad_due_since=timezone.now())


def _a_gmail_is_read_for_the_first_time(thread: OutreachThread) -> None:
    box = Mailbox(kind=Mailbox.Kind.GMAIL, address="jo@inbox.example")
    box.set_app_password("abcd")
    box.save()


def _a_deploy_waits(thread: OutreachThread) -> None:
    touches.deploy_asks()


def _four_are_being_made(thread: OutreachThread) -> None:
    for number in range(automatic_ads.AT_ONCE):
        AutomaticAd.objects.create(
            thread=thread, shop_email=f"{number}@x.example", session=Session.objects.create()
        )
    AutomaticAd.objects.update(thread=a_thread("T2", shop_email="0@x.example"))


@pytest.mark.parametrize(
    "rule",
    [
        _unsorted_email,
        _reply_still_due,
        _replied_a_moment_ago,
        _sorted_a_moment_ago,
        _a_gmail_is_read_for_the_first_time,
        _a_deploy_waits,
        _four_are_being_made,
    ],
)
def test_it_is_not_time_yet(rule: Callable[[OutreachThread], None]) -> None:
    thread = a_shop()
    rule(thread)
    automatic_ads.start_due()
    assert not AutomaticAd.objects.filter(shop_email=thread.shop_email).exists()
    assert still_due()


def test_a_gmail_never_read_to_the_end_holds_an_ad_up_an_hour_at_most() -> None:
    _a_gmail_is_read_for_the_first_time(a_shop())
    OutreachMessage.objects.filter(sender="shop").update(ad_due_since=NOW - 71 * MINUTE)
    automatic_ads.start_due()
    assert AutomaticAd.objects.exists()


def test_a_shop_that_asks_for_it_again_still_gets_its_ad() -> None:
    wants(a_shop(), id="newer", at=NOW, pile=Pile.OTHER)
    automatic_ads.start_due()
    assert AutomaticAd.objects.count() == 1


def test_one_that_needs_a_person_but_still_works_keeps_its_place() -> None:
    _four_are_being_made(a_shop())
    AutomaticAd.objects.filter(shop_email="0@x.example").update(needs="It isn't finished.")
    Session.objects.update(producer_running=True)
    automatic_ads.start_due()
    assert still_due()


def test_one_that_waits_for_a_person_leaves_its_place_to_the_next_shop() -> None:
    _four_are_being_made(a_shop())
    AutomaticAd.objects.filter(shop_email="0@x.example").update(needs="Its chat is paused.")
    automatic_ads.start_due()
    assert not still_due()


def test_two_threads_with_one_shop_get_one_ad() -> None:
    a_shop()
    wants(a_thread("T2", website=SITE, shop_email="owner@inbox.example"))
    automatic_ads.start_due()
    ad = AutomaticAd.objects.get()
    assert not still_due()
    with pytest.raises(IntegrityError), transaction.atomic():
        AutomaticAd.objects.create(thread=ad.thread, shop_email=ad.shop_email.upper())


def test_a_refused_start_leaves_nothing_and_is_tried_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_shop()
    with monkeypatch.context() as busy:
        busy.setattr("chat.api.another_session_is_busy", lambda session: True)
        automatic_ads.start_due()
    assert (Session.objects.count(), AutomaticAd.objects.count(), still_due()) == (0, 0, True)
    automatic_ads.start_due()
    assert AutomaticAd.objects.count() == 1


# --- Which product ---


def test_a_product_the_shop_linked_to_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    thread = a_shop()
    said = f"Not https://other.example/products/a. This one: www.{SITE}/products/ring."
    OutreachMessage.objects.filter(sender="shop").update(text=said)
    asked: list[str] = []

    def named(link: str) -> FoundProduct:
        asked.append(link)
        return FoundProduct(link, "Ring", "")

    monkeypatch.setattr(automatic_ads, "product_named_at", named)
    automatic_ads.start_due()
    ring = f"https://www.{SITE}/products/ring"
    assert (asked, ShopLink.objects.get(thread=thread).product_page) == ([ring], ring)
    first = its_chat(AutomaticAd.objects.get()).messages.first()
    assert first is not None and first.text.startswith(f"{ring}\n\n")


def test_an_email_that_comes_while_the_page_is_read_is_sorted_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    thread = a_shop()
    OutreachMessage.objects.filter(sender="shop").update(text=PAGE)
    monkeypatch.setattr(automatic_ads, "product_named_at", lambda link: _unsorted_email(thread))
    automatic_ads.start_due()
    assert (AutomaticAd.objects.exists(), still_due()) == (False, True)


@pytest.mark.parametrize(
    ("link", "refused", "found"),
    [
        (PAGE, True, True),
        (f"https://{SITE}/collections/all", True, False),
        (f"https://{SITE}/about", False, False),
    ],
)
def test_a_link_in_an_email_is_a_product_only_when_its_page_or_address_says_so(
    monkeypatch: pytest.MonkeyPatch, link: str, refused: bool, found: bool
) -> None:
    def downloaded(link: str, retry: Any) -> Any:
        if refused:
            raise page.PageRefused("no")
        return None

    monkeypatch.setattr(product_page_finder, "_downloaded", downloaded)
    monkeypatch.setattr(
        product_page_finder, "_read", lambda got: (FoundProduct(link, "", ""), False)
    )
    monkeypatch.setattr(page, "product_link", lambda link: link)
    assert (product_page_finder.product_named_at(link) is not None) is found


def test_a_shop_that_waited_long_still_has_its_product_searched_for_an_hour() -> None:
    wants(a_thread(website=SITE), ad_due_since=NOW - timedelta(days=1))
    assert automatic_ads.start_due() == [ShopLink.objects.get().pk]
    assert automatic_ads.start_due() == [ShopLink.objects.get().pk]
    assert not Draft.objects.exists()
    OutreachMessage.objects.filter(sender="shop").update(ad_search_since=NOW - 61 * MINUTE)
    assert automatic_ads.start_due() == []
    assert Draft.objects.get().kind == "no_page"


def test_no_product_page_is_a_row_at_once_and_no_ad(client: APIClient) -> None:
    thread = a_shop(product="")
    touches.deploy_asks()  # Holds back ads, not this row.
    automatic_ads.start_due()
    assert not AutomaticAd.objects.exists() and not still_due()
    drafts.keep()
    [row] = [row for row in rows(client) if row["kind"] == "no_page"]
    assert row["page"]["url"] == f"https://{SITE}"
    assert client.get("/api/outreach/summary/").json()["to_send"] == 1

    # Skipped, it is not owed a video either, and with its video emailed the row is gone.
    client.post(f"/api/outreach/drafts/{row['draft']}/skip/")
    assert Draft.objects.get().state == "skipped"
    client.post(f"/api/outreach/drafts/{row['draft']}/unskip/")
    _video_emailed(thread)
    drafts.keep()
    assert not Draft.objects.filter(state="waiting", kind="no_page").exists()


# --- Making it ---


def says(session: Session, text: str = "Which one?") -> None:
    """The agent asked something a minute ago, and waits."""
    messages.add(session, role=Message.Role.AGENT, text=text)
    session.messages.update(created_at=NOW - MINUTE)
    Session.objects.filter(pk=session.pk).update(
        producer_running=False, producer_idle_since=NOW - MINUTE, on_hold_since=NOW
    )


def answers(session: Session) -> int:
    return session.messages.filter(role="user", text=automatic_ads.OWN_PICK).count()


def test_a_question_is_answered_after_half_a_minute_five_times_at_most() -> None:
    ad = an_ad()
    session = its_chat(ad)
    says(session)
    Session.objects.update(producer_idle_since=timezone.now())
    looked_after(ad)
    assert answers(session) == 0

    for _ in range(automatic_ads.MOST_QUESTIONS + 1):
        says(session)
        looked_after(ad)
    assert answers(session) == automatic_ads.MOST_QUESTIONS
    assert ad.needs == "It still asks after 5 answers."


def test_it_answers_nothing_once_staff_did_anything_in_the_chat(client: APIClient) -> None:
    ad = an_ad()
    session = its_chat(ad)
    client.get(f"/api/sessions/{session.pk}/messages/")
    ad.refresh_from_db()
    assert ad.taken_over_at is None

    client.post(f"/api/sessions/{session.pk}/pause/")
    ad.refresh_from_db()
    assert ad.taken_over_at is not None
    Session.objects.update(paused_at=None)
    says(session)
    looked_after(ad)
    assert (answers(session), ad.needs) == (0, "It waits for your answer.")


def an_open_card(session: Session) -> PlanCard:
    return PlanCard.objects.create(session=session, card={"questions": []})


@pytest.mark.parametrize("button", ["messages/", "plan-cards/{card}/answer/"])
def test_writing_or_answering_the_card_takes_the_chat_over(client: APIClient, button: str) -> None:
    ad = an_ad()
    session = its_chat(ad)
    path = button.format(card=an_open_card(session).pk)
    client.post(f"/api/sessions/{session.pk}/{path}", {"text": "Wait"}, format="json")
    ad.refresh_from_db()
    assert ad.taken_over_at is not None


@pytest.mark.parametrize("meanwhile", ["taken_over", "paused"])
def test_staff_who_come_while_the_card_is_prepared_win(
    monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    ad = an_ad()
    session = its_chat(ad)
    card = an_open_card(session)

    def staff_act(session: Session) -> None:
        if meanwhile == "paused":
            Session.objects.update(paused_at=NOW)
        else:
            AutomaticAd.objects.update(taken_over_at=NOW)

    monkeypatch.setattr("agents.plan_card.prepare_for_answer", staff_act)
    looked_after(ad)
    card.refresh_from_db()
    session.refresh_from_db()
    assert (card.answered_at, ad.cards_answered) == (None, 0)
    assert (session.paused_at is not None) is (meanwhile == "paused")


def test_a_seventh_card_is_left_for_a_person() -> None:
    ad = an_ad(cards_answered=automatic_ads.MOST_CARDS)
    session = its_chat(ad)
    card = an_open_card(session)
    says(session)
    looked_after(ad)
    card.refresh_from_db()
    assert card.answered_at is None and ad.needs.startswith("It asks for a new pick again")


def _paused(session: Session) -> None:
    Session.objects.update(paused_at=NOW)


def _stopped(session: Session) -> None:
    notices.post_notice(
        Product.objects.create(session=session, product_url=PAGE),
        notices.PRODUCER_STOPPED,
        "It stopped.",
        Message.Level.PROBLEM,
    )


def _wants_a_photo(session: Session) -> None:
    Product.objects.create(session=session, product_url=PAGE, page_text="A chain")


def _too_dear(session: Session) -> None:
    call = {"attempt": 1, "handoff": {}, "outcome": "ok", "duration_ms": 1}
    ModelCall.objects.create(session=session, cost_usd=Decimal("20.01"), **call)


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        (_paused, "Its chat is paused."),
        (_stopped, "Its chat stopped."),
        (_wants_a_photo, "It asks for a product photo."),
        (_too_dear, "It has cost more than $20, so AdForge paused it."),
    ],
)
def test_it_asks_for_a_person(
    client: APIClient, trouble: Callable[[Session], None], reason: str
) -> None:
    ad = an_ad()
    session = its_chat(ad)
    says(session)
    trouble(session)
    looked_after(ad)
    assert (ad.needs, answers(session)) == (reason, 0)
    [row] = rows(client)
    assert (row["kind"], row["reason"]) == ("needs_you", reason)
    assert client.get("/api/outreach/summary/").json()["to_send"] == 1


def test_it_is_paused_for_its_cost_once() -> None:
    ad = an_ad()
    session = its_chat(ad)
    _too_dear(session)
    looked_after(ad)
    Session.objects.update(paused_at=None)
    looked_after(ad)
    session.refresh_from_db()
    assert session.paused_at is None


def test_a_pause_that_failed_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    ad = an_ad()
    session = its_chat(ad)
    _too_dear(session)

    def breaks(session: Session) -> None:
        raise RuntimeError

    with monkeypatch.context() as broken, pytest.raises(RuntimeError):
        broken.setattr("agents.pause.pause", breaks)
        automatic_ads.look_after(ad.pk)
    looked_after(ad)
    session.refresh_from_db()
    assert session.paused_at is not None


def test_an_ad_being_made_comes_last_and_a_no_takes_its_row_away(client: APIClient) -> None:
    ad = an_ad()
    other = a_thread("T2", shop_email="jo@birch.example")
    Draft.objects.create(thread=other, kind="no_page")
    assert [row["kind"] for row in rows(client)] == ["no_page", "being_made"]
    OutreachThread.objects.filter(pk=ad.thread_id).update(never_write=True)
    assert [row["kind"] for row in rows(client)] == ["no_page"]


def test_an_ad_not_finished_after_two_hours_needs_a_person() -> None:
    ad = an_ad(started_at=NOW - timedelta(hours=2, minutes=1))
    assert looked_after(ad).needs == "It isn't finished after 2 hours."


def test_a_status_staff_gave_stays_and_takes_the_row_away(client: APIClient) -> None:
    ad = an_ad()
    session = its_chat(ad)
    assert [row["kind"] for row in rows(client)] == ["being_made"]
    assert client.get("/api/outreach/summary/").json()["to_send"] == 0
    failed = StaffStatus.objects.create(name="Failed", position=7)
    StaffNote.objects.create(session=session).statuses.add(failed)
    assert rows(client) == []

    finish(session, 1)
    Session.objects.update(producer_running=False)
    looked_after(ad)
    assert ad.finished_at is not None
    assert list(session.staff_note.statuses.all()) == [failed]


def test_a_deleted_chat_ends_the_work_and_the_shop_gets_no_second_ad() -> None:
    ad = an_ad()
    Session.objects.update(deleted_at=NOW)
    assert looked_after(ad).finished_at is not None
    wants(ad.thread, id="again")
    automatic_ads.start_due()
    assert AutomaticAd.objects.count() == 1


def test_a_shop_whose_ad_is_being_made_is_owed_none_until_staff_take_it() -> None:
    ad = an_ad()
    OutreachMessage.objects.filter(sender="shop").update(at=NOW - timedelta(days=3))
    assert not silence.is_owed(ad.thread, chats.Shops())


# --- The switch ---


def test_the_switch_is_off_until_staff_turn_it_on(client: APIClient, julian: User) -> None:
    OutreachSettings.objects.all().delete()
    url = "/api/outreach/ad-by-itself/"
    assert client.get("/api/outreach/writing/").json()["ad_by_itself_on"] is False
    assert client.post(url, {"on": True}, format="json").json() == {"on": True}
    row = OutreachSettings.current()
    assert row.automatic_ads_by == julian and row.automatic_reply_on_since is None
    since = row.automatic_ads_on_since
    client.post(url, {"on": True}, format="json")
    assert OutreachSettings.current().automatic_ads_on_since == since
    assert client.get("/api/outreach/writing/").json()["ad_by_itself_on"] is True
    client.post(url, {"on": False}, format="json")
    assert OutreachSettings.current().automatic_ads_on_since is None
    assert client.post(url, {"on": "yes"}, format="json").status_code == 400
    shop = signed_in_client(User.objects.create_user("shop@x.example"))
    assert shop.post(url, {"on": True}, format="json").status_code == 403
