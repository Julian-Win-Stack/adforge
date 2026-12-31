"""The follow-up that goes by itself to a shop silent after its video (spec #2174). The mailbox is
a fake; nothing is sent to a shop."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import founding_offer
from accounts.models import Card
from activity import shops
from activity.models import Row, SharedAnswer, StaffViewer
from chat.models import SharedVideo
from outreach import (
    automatic_follow_up,
    chats,
    drafts,
    letters,
    shop_time,
    silence,
    tasks,
    writing,
)
from outreach.errors import MailboxDown, NotSent
from outreach.models import (
    AutomaticAd,
    Draft,
    LoweredInbox,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
    WrongLink,
)

from .test_automatic_reply import held_elsewhere
from .test_inbox_limits import FakeLimits, limits
from .test_silent_shops import DAY, looked_into, played, said, silent
from .test_to_send import FakeMail, a_chat, a_thread, client, julian, mail, wrote

__all__ = ["client", "julian", "limits", "looked_into", "mail"]  # Fixtures.

pytestmark = pytest.mark.django_db

HOUR = timedelta(hours=1)
WATCHED = """Hi,

It's Julian, I made the video ad I sent you. Was something off with it?

Please just reply with a letter. You can be harsh, I'm building this alone and I truly want to understand you.

A: Watched it, the ad wasn't good enough
B: The ad was fine, I just don't need video ads
C: $20 is too much (tell me and I'll give you a discount)
D: It's good, I just haven't posted it yet

Julian"""  # noqa: E501
NOT_WATCHED = """Hi,

It's Julian, I made the video ad I sent you. Was something off with it?

Please just reply with a letter. You can be harsh, I'm building this alone and I truly want to understand you.

A: Haven't watched it yet
B: Watched it, the ad wasn't good enough
C: The ad was fine, I just don't need video ads
D: $20 is too much (tell me and I'll give you a discount)
E: It's good, I just haven't posted it yet

Julian"""  # noqa: E501


@pytest.fixture(autouse=True)
def daytime(looked_into: None, limits: FakeLimits, monkeypatch: pytest.MonkeyPatch) -> None:
    """The switch came on long ago, and it is daytime at every shop."""
    OutreachSettings.current()
    OutreachSettings.objects.update(automatic_follow_ups_on_since=timezone.now() - 30 * DAY)
    monkeypatch.setattr(shop_time, "is_open", lambda thread, now: True)


def watched(hours_ago: float = 2.1, **more: Any) -> tuple[OutreachThread, SharedVideo]:
    """A silent shop that got its video a day ago and watched it so long ago."""
    thread, link = silent(days=1, **more)
    played(link)
    Row.objects.filter(shared_video=link).update(at=timezone.now() - hours_ago * HOUR)
    return thread, link


def video_of(thread: OutreachThread) -> OutreachMessage:
    return thread.messages.filter(text__contains="/watch/").latest("at")


# --- The whole way ---


def test_a_shop_that_watched_gets_one_follow_up_2_hours_later(
    client: APIClient, mail: FakeMail
) -> None:
    thread, link = watched(hours_ago=1.9)
    tasks.send_follow_ups()
    assert mail.sent == []

    Row.objects.filter(shared_video=link).update(at=timezone.now() - 2.1 * HOUR)
    tasks.send_follow_ups()
    assert mail.sent == [(thread, WATCHED)]
    draft = Draft.objects.get()
    assert (draft.automatic, draft.kind, draft.state) == (True, "follow_up", "sent")

    # Never a second one, by itself or on To send, however long the shop stays silent.
    OutreachMessage.objects.update(at=timezone.now() - 9 * DAY)
    tasks.send_follow_ups()
    drafts.keep()
    assert (len(mail.sent), Draft.objects.count()) == (1, 1)

    letter = letters.read(said(thread, "C"))
    assert letter and "$20 is too much" in letter.says
    [row] = client.get("/api/activity/shops/").json()["shops"]
    assert any(fact.startswith("automatic follow-up sent ") for fact in row["facts"])
    whole = shops.one(row["key"], "https://app.example")
    assert whole and whole["follow_up_at"] == draft.sent_at


def test_a_shop_that_did_not_watch_gets_it_after_3_days(mail: FakeMail) -> None:
    thread, _ = silent(days=2.9)
    automatic_follow_up.send_due()
    assert mail.sent == []
    thread.messages.update(at=timezone.now() - 3.1 * DAY)
    automatic_follow_up.send_due()
    assert mail.sent == [(thread, NOT_WATCHED)]


def test_a_video_sent_as_a_file_counts_as_not_watched(mail: FakeMail) -> None:
    thread = a_thread()
    wrote(thread, "Here: https://drive.google.com/file/d/abc/view", at=timezone.now() - 3.1 * DAY)
    thread.messages.exclude(text__contains="drive").update(at=timezone.now() - 5 * DAY)
    automatic_follow_up.send_due()
    assert mail.sent == [(thread, NOT_WATCHED)]


def test_the_words_for_several_videos_and_another_price() -> None:
    text = writing.automatic_follow_up(watched=True, several=True, price=15)
    assert "I made the video ads I sent you" in text and "Was something off with them?" in text
    assert "A: Watched them, the ads weren't good enough\nB: The ads were fine" in text
    assert "C: $15 is too much (tell me and I'll give you a discount)\nD: They're good" in text


# --- When it is due ---


def test_a_staff_look_and_a_play_that_never_moved_are_no_watch() -> None:
    thread, link = silent(days=1)
    StaffViewer.objects.create(viewer="staff")
    played(link, viewer="staff")
    played(link, viewer="shop", started=False, furthest=0.0, ended=False)
    assert silence.due_by_itself(video_of(thread)) == (video_of(thread).at + 3 * DAY, False)


# --- What keeps it from going ---


def keeps(thread: OutreachThread) -> bool:
    return automatic_follow_up._waits(thread, chats.Shops())


def _on_since_after(thread: OutreachThread, link: SharedVideo) -> None:
    OutreachSettings.objects.update(automatic_follow_ups_on_since=timezone.now() - 2 * HOUR)


def _wrote_from_another_thread(thread: OutreachThread, link: SharedVideo) -> None:
    said(a_thread("other", shop_email=thread.shop_email.upper()), "Nice!", pile="other")


def _unsorted(thread: OutreachThread, link: SharedVideo) -> None:
    said(thread, "I am away", pile="not_sorted")


def _answered_under_the_video(thread: OutreachThread, link: SharedVideo) -> None:
    SharedAnswer.objects.create(shared_video=link, viewer="v", answer="yes")


def _wrote_by_hand(thread: OutreachThread, link: SharedVideo) -> None:
    wrote(thread, "Did you see it?", at=timezone.now() - HOUR)


def _said_no(thread: OutreachThread, link: SharedVideo) -> None:
    OutreachThread.objects.update(never_write=True)


def _opened_its_link(thread: OutreachThread, link: SharedVideo) -> None:
    ShopLink.objects.create(thread=thread, email=thread.shop_email, opened_at=timezone.now())


def _has_an_account(thread: OutreachThread, link: SharedVideo) -> None:
    User.objects.create_user(username="Sales@Oakridge.example")


def _bounced(thread: OutreachThread, link: SharedVideo) -> None:
    said(thread, "Your message wasn't delivered to tom@oakridge.example", pile="machine")


def _said_no_from_another_address(thread: OutreachThread, link: SharedVideo) -> None:
    a_thread("other", shop_email="hello@oakridge.example", never_write=True)


def _made_an_ad_from_its_gmail(thread: OutreachThread, link: SharedVideo) -> None:
    owner = User.objects.create_user(username="tom.b@gmail.com")
    a_chat(name="Mine", owner=owner, page="https://oakridge.example/products/board")


def _followed_up_by_hand_before(thread: OutreachThread, link: SharedVideo) -> None:
    wrote(thread, "Hi,\n\nA: Good\nB: Bad\n\nJulian", at=timezone.now() - 1.5 * DAY)


def _another_machines_video(thread: OutreachThread, link: SharedVideo) -> None:
    text = f"{video_of(thread).text} https://app.example/watch/not-known-here"
    OutreachMessage.objects.filter(pk=video_of(thread).pk).update(text=text)


def _bounced_in_gmail(thread: OutreachThread, link: SharedVideo) -> None:
    gmail = Mailbox.objects.create(
        kind="gmail", address="j@gmail.com", last_checked_at=timezone.now()
    )
    OutreachThread.objects.filter(pk=thread.pk).update(mailbox=gmail)
    said(thread, "Address rejected", pile="machine")


def _asked_which_ads_go(thread: OutreachThread, link: SharedVideo) -> None:
    a_chat("Ready to send")
    a_chat("Ready to send")


def _wrong_link_dismissed(thread: OutreachThread, link: SharedVideo) -> None:
    WrongLink.objects.create(
        message=video_of(thread), shared_video=link, dismissed_at=timezone.now()
    )


def _only_a_machine_answered(thread: OutreachThread, link: SharedVideo) -> None:
    thread.messages.filter(sender="shop").update(pile="machine")


def _one_from_its_inbox_may_have_gone(thread: OutreachThread, link: SharedVideo) -> None:
    other = a_thread("busy", shop_email="a@b.example", website="", inbox=thread.inbox)
    Draft.objects.create(
        thread=other, kind="follow_up", automatic=True, send_began_at=timezone.now()
    )


def _another_email_waits(thread: OutreachThread, link: SharedVideo) -> None:
    Draft.objects.create(thread=thread, kind="unclear_reply")


def _an_ad_is_made(thread: OutreachThread, link: SharedVideo) -> None:
    AutomaticAd.objects.create(
        thread=thread, shop_email=thread.shop_email.lower(), session=a_chat(name="Its ad")
    )


def _wrong_link(thread: OutreachThread, link: SharedVideo) -> None:
    WrongLink.objects.create(message=video_of(thread), shared_video=link)


def _inbox_wrote_just_now(thread: OutreachThread, link: SharedVideo) -> None:
    other = a_thread("busy", shop_email="a@b.example", inbox=thread.inbox)
    wrote(other, "Hello", at=timezone.now() - timedelta(minutes=5))


def _mailbox_unread(thread: OutreachThread, link: SharedVideo) -> None:
    Mailbox.objects.update(last_checked_at=timezone.now() - 2 * HOUR)


@pytest.mark.parametrize(
    "happened",
    [
        _on_since_after,
        _wrote_from_another_thread,
        _unsorted,
        _answered_under_the_video,
        _wrote_by_hand,
        _said_no,
        _opened_its_link,
        _has_an_account,
        _bounced,
        _said_no_from_another_address,
        _made_an_ad_from_its_gmail,
        _followed_up_by_hand_before,
        _another_machines_video,
        _bounced_in_gmail,
        _asked_which_ads_go,
        _wrong_link_dismissed,
        _only_a_machine_answered,
        _one_from_its_inbox_may_have_gone,
        _another_email_waits,
        _an_ad_is_made,
        _wrong_link,
        _inbox_wrote_just_now,
        _mailbox_unread,
    ],
)
def test_what_keeps_it_from_going(
    happened: Callable[[OutreachThread, SharedVideo], None],
) -> None:
    thread, link = watched()
    assert not keeps(thread)
    happened(thread, link)
    thread.refresh_from_db()
    assert keeps(thread)


def test_a_machine_reply_a_card_elsewhere_or_a_public_address_keeps_nothing() -> None:
    thread, _ = watched(shop_email="tom@gmail.com")
    Card.objects.create(
        email="someone.else@gmail.com",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
    )
    said(thread, "We got your message, ticket 4", pile="machine")
    User.objects.create_user(username="someone.else@gmail.com")
    assert not keeps(thread)


def test_a_card_at_the_shops_address_keeps_it(julian: User) -> None:
    thread, _ = watched()
    owner = User.objects.create_user(username="other@elsewhere.example")
    Card.objects.create(
        user=owner,
        email=thread.shop_email,
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
    )
    assert keeps(thread)


def test_nothing_goes_with_the_switch_off_or_a_gmail_still_read_first(mail: FakeMail) -> None:
    watched()
    gmail = Mailbox.objects.create(kind="gmail", address="j@gmail.com", app_password_encrypted="x")
    automatic_follow_up.send_due()
    gmail.delete()
    OutreachSettings.objects.update(automatic_follow_ups_on_since=None)
    automatic_follow_up.send_due()
    assert mail.sent == []


# --- Read again right before ---


def test_an_answer_that_came_in_just_now_or_an_unread_thread_stops_it(mail: FakeMail) -> None:
    thread, _ = watched()

    def down(thread: OutreachThread) -> None:
        raise MailboxDown("Instantly didn't answer.")

    mail.on_refresh = down
    automatic_follow_up.send_due()
    mail.on_refresh = lambda one: said(thread, "I love it")
    automatic_follow_up.send_due()
    assert (mail.sent, Draft.objects.count()) == ([], 0)


def other_shop(n: int, **more: Any) -> None:
    """Another shop that watched: no video link of its own is needed."""
    facts = {
        "shop_email": f"a@s{n}.example",
        "website": f"s{n}.example",
        "inbox": f"i{n}@a.example",
    }
    thread = a_thread(f"t{n}", **{**facts, **more})
    thread.messages.update(at=timezone.now() - 5 * DAY)
    wrote(thread, f"https://drive.google.com/file/d/{n}", at=timezone.now() - 3.1 * DAY)


def test_one_shop_with_two_addresses_gets_one(mail: FakeMail) -> None:
    other_shop(1, inbox="one@a.example", website="s.example")
    other_shop(2, inbox="two@a.example", website="s.example")
    automatic_follow_up.send_due()
    automatic_follow_up.send_due()
    drafts.keep()
    assert (len(mail.sent), Draft.objects.count()) == (1, 1)


def test_a_no_that_comes_as_it_is_marked_stops_it(mail: FakeMail) -> None:
    thread, _ = watched()
    _said_no_from_another_address(thread, SharedVideo.objects.get())
    automatic_follow_up._send(thread, chats.Shops())
    assert mail.sent == []


def test_gmail_answers_the_shop_and_never_a_ticket_robot(mail: FakeMail) -> None:
    thread, _ = watched()
    gmail = Mailbox.objects.create(
        kind="gmail", address="j@gmail.com", last_checked_at=timezone.now()
    )
    OutreachThread.objects.filter(pk=thread.pk).update(mailbox=gmail)
    thread.messages.filter(sender="shop").update(pile="machine", answer_to="noreply@desk.example")
    automatic_follow_up.send_due()
    assert len(mail.sent) == 1 and mail.answered is None


def test_one_inbox_sends_one_a_round_and_a_round_reads_4_shops(mail: FakeMail) -> None:
    for n in range(2):
        other_shop(n, inbox="same@a.example")
    automatic_follow_up.send_due()
    assert len(mail.sent) == 1
    for n in range(2, 8):
        other_shop(n)
    automatic_follow_up.send_due()
    assert len(mail.sent) == 5


def test_one_shops_trouble_never_stops_the_others(
    mail: FakeMail, monkeypatch: pytest.MonkeyPatch
) -> None:
    def is_open(thread: OutreachThread, now: datetime) -> bool:
        if thread.external_id == "t1":
            raise ValueError
        return True

    monkeypatch.setattr(shop_time, "is_open", is_open)
    for n in range(3):
        other_shop(n)
    automatic_follow_up.send_due()
    assert {thread.external_id for thread, _ in mail.sent} == {"t0", "t2"}


@pytest.mark.parametrize(
    ("kind", "sent", "goes"),
    [
        ("instantly", (34, 4), True),
        ("instantly", (35, 4), False),
        ("gmail", (29, 29), True),
        ("gmail", (30, 30), False),
    ],
)
def test_an_instantly_inbox_sends_35_a_day_and_a_gmail_one_30(
    mail: FakeMail,
    limits: FakeLimits,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    sent: tuple[int, int],
    goes: bool,
) -> None:
    watched()
    if kind == "gmail":
        Mailbox.objects.update(kind=kind, address="al@gmail.com", all_searched_at=timezone.now())
    monkeypatch.setattr(mail, "sent_since", lambda thread, since: sent)
    automatic_follow_up.send_due()
    assert bool(mail.sent) is goes
    assert bool(limits.read) is (kind == "instantly")


def due_in_one_inbox(count: int) -> None:
    for n in range(count):
        other_shop(n, inbox="same@a.example")


def all_day(mail: FakeMail, monkeypatch: pytest.MonkeyPatch, campaigns: int = 0) -> int:
    """Every round of a day, one inbox's follow-ups one after the other, once its campaigns sent
    so many. How many follow-ups went."""
    monkeypatch.setattr(automatic_follow_up, "_wrote_lately", lambda thread, now: False)
    monkeypatch.setattr(
        mail, "sent_since", lambda thread, since: (campaigns + len(mail.sent), len(mail.sent))
    )
    before = -1
    while before != len(mail.sent):
        before = len(mail.sent)
        automatic_follow_up.send_due()
    return len(mail.sent)


@pytest.mark.parametrize(
    ("due", "campaigns", "goes", "limit"),
    [
        (3, 0, 3, 30),
        (7, 0, 7, 28),
        (7, 30, 5, 28),  # The campaigns were first: the rest goes the next day.
    ],
)
def test_follow_ups_go_first_and_the_campaigns_get_what_is_left_of_35(
    mail: FakeMail,
    limits: FakeLimits,
    monkeypatch: pytest.MonkeyPatch,
    due: int,
    campaigns: int,
    goes: int,
    limit: int,
) -> None:
    due_in_one_inbox(due)
    assert all_day(mail, monkeypatch, campaigns) == goes
    assert limits.campaign_limit("same@a.example") == limit


def test_room_is_kept_for_a_follow_up_due_later_today(
    limits: FakeLimits, monkeypatch: pytest.MonkeyPatch
) -> None:
    due_in_one_inbox(7)
    today = timezone.now() - 2 * HOUR  # So that there are 22 hours left of it.
    monkeypatch.setattr(automatic_follow_up, "_today", lambda: today)
    Row.objects.update(at=timezone.now() - 1 * HOUR)
    automatic_follow_up.send_due()
    assert limits.campaign_limit("same@a.example") == 28


def test_with_a_limit_that_can_not_be_lowered_only_what_it_leaves_goes(
    mail: FakeMail, limits: FakeLimits, monkeypatch: pytest.MonkeyPatch
) -> None:
    due_in_one_inbox(7)
    limits.fails = "refused"
    assert all_day(mail, monkeypatch) == 5
    # That inbox has no room left, and takes no other one's place.
    refreshed: list[OutreachThread] = []
    mail.on_refresh = refreshed.append
    automatic_follow_up.send_due()
    assert refreshed == []
    limits.fails = ""
    assert all_day(mail, monkeypatch) == 7


def test_an_inbox_with_no_limit_gets_one_for_the_day(mail: FakeMail, limits: FakeLimits) -> None:
    due_in_one_inbox(1)
    limits.now["same@a.example"] = None
    limits.fails = "refused"
    automatic_follow_up.send_due()
    assert mail.sent == []
    limits.fails = ""
    automatic_follow_up.send_due()
    assert (len(mail.sent), limits.now["same@a.example"]) == (1, 34)


def test_emails_sent_by_hand_take_room_from_the_campaigns_too(limits: FakeLimits) -> None:
    due_in_one_inbox(2)
    limits.beside["same@a.example"] = 10
    automatic_follow_up.send_due()
    assert limits.now["same@a.example"] == 23
    # Also after the last follow-up of the day, but never in an inbox without any.
    OutreachThread.objects.update(never_write=True)
    limits.beside.update({"same@a.example": 5, "other@a.example": 20})
    automatic_follow_up.send_due()
    assert limits.now == {"same@a.example": 20}


def test_no_room_is_taken_for_shops_closed_for_the_rest_of_the_day(
    limits: FakeLimits, monkeypatch: pytest.MonkeyPatch
) -> None:
    due_in_one_inbox(7)
    monkeypatch.setattr(shop_time, "is_open", lambda thread, now: False)
    automatic_follow_up.send_due()
    assert limits.asked == []


def test_with_instantly_down_its_follow_ups_wait(mail: FakeMail, limits: FakeLimits) -> None:
    due_in_one_inbox(1)
    limits.fails = "down"
    automatic_follow_up.send_due()
    assert mail.sent == []


def test_the_campaigns_get_their_limit_back_the_next_day_or_with_the_switch_off(
    limits: FakeLimits, monkeypatch: pytest.MonkeyPatch
) -> None:
    due_in_one_inbox(7)
    automatic_follow_up.send_due()
    OutreachThread.objects.update(never_write=True)
    automatic_follow_up.send_due()
    assert limits.campaign_limit("same@a.example") == 28
    LoweredInbox.objects.update(day=timezone.now().date() - 2 * DAY)
    automatic_follow_up.send_due()
    assert limits.campaign_limit("same@a.example") == 30

    OutreachThread.objects.update(never_write=False)
    automatic_follow_up.send_due()
    assert limits.campaign_limit("same@a.example") == 28
    OutreachSettings.objects.update(automatic_follow_ups_on_since=None)
    automatic_follow_up.send_due()
    assert limits.campaign_limit("same@a.example") == 30


def test_our_own_count_holds_when_the_mailbox_is_behind(
    mail: FakeMail, monkeypatch: pytest.MonkeyPatch
) -> None:
    thread, _ = watched()
    today = timezone.now() - timedelta(seconds=1)
    monkeypatch.setattr(automatic_follow_up, "_today", lambda: today)
    monkeypatch.setattr(automatic_follow_up, "_wrote_lately", lambda thread, now: False)
    busy = a_thread("busy", shop_email="a@b.example", website="", inbox=thread.inbox)
    for _ in range(35):
        wrote(busy, "Hello", at=timezone.now())
    automatic_follow_up.send_due()
    assert mail.sent == []


# --- At most once ---


def test_one_that_may_have_gone_is_never_sent_again_and_is_told(
    mail: FakeMail, sentry_events: list[dict[str, Any]]
) -> None:
    thread, _ = watched()
    mail.fails = NotSent("Instantly stopped answering.", may_have_gone=True)
    automatic_follow_up.send_due()
    mail.fails = None
    automatic_follow_up.send_due()
    draft = Draft.objects.get()
    assert (mail.sent, draft.state) == ([], "waiting")
    assert "Look in the thread" in draft.send_problem
    assert "automatic_follow_up_may_not_have_gone" in str(sentry_events)

    # The thread turns out to hold it.
    wrote(thread, WATCHED, at=timezone.now())
    drafts.keep()
    draft.refresh_from_db()
    assert (draft.state, draft.automatic) == ("sent", True)


def test_a_crash_while_sending_is_told_and_never_sent_again(
    mail: FakeMail, sentry_events: list[dict[str, Any]]
) -> None:
    watched()
    mail.fails = RuntimeError("?")
    automatic_follow_up.send_due()
    mail.fails = None
    automatic_follow_up.send_due()
    assert mail.sent == [] and Draft.objects.get().send_problem == drafts.STOPPED
    assert "automatic_follow_up_may_not_have_gone" in str(sentry_events)


def test_one_that_surely_did_not_go_is_tried_again(mail: FakeMail) -> None:
    watched()
    mail.fails = NotSent("Instantly is down.", may_have_gone=False)
    automatic_follow_up.send_due()
    assert not Draft.objects.exists()
    mail.fails = None
    automatic_follow_up.send_due()
    assert len(mail.sent) == 1


def test_it_is_marked_before_it_goes(mail: FakeMail) -> None:
    watched()
    seen: list[bool] = []
    mail.while_sending = lambda: seen.append(Draft.objects.get().send_began_at is not None)
    automatic_follow_up.send_due()
    assert seen == [True]


def test_two_rounds_at_once_send_one(mail: FakeMail) -> None:
    watched()
    with held_elsewhere(tasks._FOLLOW_UPS_LOCK, "all"):
        tasks.send_follow_ups()
    assert mail.sent == []


# --- To send ---


def test_one_that_could_not_go_for_2_days_waits_on_to_send() -> None:
    thread, link = watched(hours_ago=49)
    thread.messages.update(at=timezone.now() - 4 * DAY)
    drafts.keep()
    assert not Draft.objects.exists()
    Row.objects.filter(shared_video=link).update(at=timezone.now() - 51 * HOUR)
    drafts.keep()
    draft = Draft.objects.get()
    assert (draft.kind, draft.state, draft.automatic) == ("follow_up", "waiting", False)
    assert keeps(thread)


def test_a_shop_that_came_to_the_app_does_not_wait_on_to_send() -> None:
    thread, link = watched()
    thread.messages.update(at=timezone.now() - 9 * DAY)
    Row.objects.filter(shared_video=link).update(at=timezone.now() - 8 * DAY)
    _opened_its_link(thread, link)
    drafts.keep()
    assert not Draft.objects.exists()


# --- The switch ---


def test_the_switch_is_on_from_the_start_and_only_staff_turn_it(client: APIClient) -> None:
    OutreachSettings.objects.all().delete()
    before = timezone.now()
    assert client.get("/api/outreach/writing/").json()["automatic_follow_ups_on"] is True
    row = OutreachSettings.objects.get()
    assert row.automatic_follow_ups_on_since and row.automatic_follow_ups_on_since >= before

    address = "/api/outreach/automatic-follow-ups/"
    assert client.post(address, {"on": False}, format="json").json() == {"on": False}
    assert client.get("/api/outreach/writing/").json()["automatic_follow_ups_on"] is False
    assert APIClient().post(address, {"on": True}, format="json").status_code in (401, 403)


def test_a_row_made_before_the_switch_existed_has_it_on() -> None:
    """What the deploy's migration gives the live row: the database's own default."""
    OutreachSettings.objects.all().delete()
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO outreach_outreachsettings (late_after_hours) VALUES (24)")
    assert OutreachSettings.objects.get().automatic_follow_ups_on_since is not None
