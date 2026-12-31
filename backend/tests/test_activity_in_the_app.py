"""Staff's In the app tab (activity/in_the_app.py): every shop with an account, by when it last
really came. What a real visit is has its own tests (test_activity_story.py)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test.utils import CaptureQueriesContext

from accounts.models import CardPage, MoreAdsAsk, TermsVersion
from activity import in_the_app, staff_looks
from activity.models import OwnAccount, Row, SharedAnswer, Visit
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo
from outreach.models import Mailbox, OutreachThread, ShopLink

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

# Dec 30 2026, 6:45 PM Pacific.
NOW = datetime(2026, 12, 31, 2, 45, tzinfo=UTC)
AD = {"what": "finished_ad", "ad": 1, "length": 16.0, "furthest": 16.0, "started": True}


@pytest.fixture(autouse=True)
def julian() -> User:
    cache.clear()
    began = NOW - timedelta(days=60)
    MigrationRecorder.Migration.objects.filter(app="activity").update(applied=began)
    return User.objects.create_user("julian@example.com", "julian@example.com", is_staff=True)


def ago(*, days: float = 0, minutes: float = 0) -> datetime:
    return NOW - timedelta(days=days, minutes=minutes)


def shop(name: str, joined: datetime | None = None) -> User:
    email = f"hi@{name}.example"
    return User.objects.create_user(email, email, date_joined=joined or ago(days=20))


def came(user: User, start: datetime, seconds: float, **more: Any) -> Visit:
    end = start + timedelta(seconds=seconds)
    given = {"page": f"p{start.timestamp()}", "device": "computer", "browser": "Chrome"} | more
    return Visit.objects.create(
        user=user, started_at=start, **({"last_seen_at": end, "ended_at": end} | given)
    )


def did(user: User, at: datetime, kind: str, **details: Any) -> Row:
    return Row.objects.create(user=user, kind=kind, at=at, details=details)


def sent(user: User, by: User) -> SharedVideo:
    """An ad emailed to this shop."""
    box, _ = Mailbox.objects.get_or_create(kind=Mailbox.Kind.INSTANTLY)
    name = user.email.split("@")[1].split(".")[0].capitalize()
    thread = OutreachThread.objects.create(
        mailbox=box, external_id=user.email, shop_email=user.email, shop_name=name
    )
    shown = messages.add(
        Session.objects.create(owner=by, name=name),
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, f"{name}.mp4", ad=1)],
    )
    link = SharedVideo.objects.create(attachment=shown.attachments.get(), made_by=by)
    text = f"https://app.example/watch/{link.token}"
    thread.messages.create(external_id=name, sender="julian", text=text, at=ago(days=9))
    return link


def on(link: SharedVideo, at: datetime, kind: str, **details: Any) -> Row:
    session = link.attachment.message.session
    return Row.objects.create(
        shared_video=link, session=session, kind=kind, at=at, viewer="w1", details=details
    )


def tab() -> dict[str, Any]:
    return in_the_app.everything(now=NOW)


def only() -> dict[str, Any]:
    rows: list[dict[str, Any]] = tab()["shops"]
    assert len(rows) == 1
    return rows[0]


def said(row: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [(one["at"], one["tag"], one["words"]) for one in row["lines"]]


def test_a_row_tells_the_last_day_it_came_and_what_it_did(julian: User) -> None:
    scrubs = shop("scrubs", ago(days=7.8))
    link = sent(scrubs, julian)
    for start, on_screen in ((66, 60), (50, 180)):
        came(scrubs, ago(minutes=start), on_screen)
    did(scrubs, ago(minutes=65.5), "play", **AD)
    # 2 min 4 s of 2 min 43 s away.
    came(scrubs, ago(minutes=23), 20)
    came(scrubs, ago(minutes=23) + timedelta(seconds=144), 19)
    came(scrubs, ago(minutes=35), 10, by_staff=True)
    on(link, ago(minutes=72), "shared_opened")
    on(link, ago(minutes=71), "shared_play", furthest=16.0, length=16.0)
    on(link, ago(minutes=70), "shared_locked")
    # The day before, only the link was opened: that is no day it came.
    on(link, ago(days=1), "shared_opened")

    row = only()
    assert (row["name"], row["email"], row["day"]) == ("Scrubs", scrubs.email, "Today")
    assert said(row) == [
        ("6:22 PM", "3 min · 39 s on screen", "Only looked"),
        ("5:55 PM", "3 min", "Only looked"),
        ("5:39 PM", "1 min", "Played finished ad 1"),
        (
            "5:34 PM",
            "video you emailed",
            "Watched Ad 1 to the end, pressed Download and was asked for a card",
        ),
    ]
    assert row["visits"] == "4 real visits on 2 days · before today: Dec 22"
    assert (row["more"], row["on_now_since"], row["warnings"]) == (0, None, [])
    assert row["how_far"] == {"words": "Watched their ad", "money": False}


def test_quick_looks_and_staffs_looks_move_no_row(julian: User) -> None:
    rogue, teappo = shop("rogue", ago(days=14)), shop("teappo", ago(days=12))
    came(teappo, ago(days=12), 300)
    came(rogue, ago(days=2), 0)
    came(rogue, ago(minutes=100), 1)
    came(rogue, ago(minutes=30), 900, by_staff=True)
    found = tab()
    assert [one["name"] for one in found["shops"]] == [teappo.email, rogue.email]
    assert found["shops"][1]["email"] == ""
    assert found["shops"][1]["day"] == "Wed Dec 16"
    assert found["shops"][1]["visits"] == "1 real visit · 2 quick looks since, last today, 5:05 PM"
    assert found["counts"]["today"] == 0


def test_what_was_done_on_a_sent_video_alone_is_a_day_it_came(julian: User) -> None:
    pella, older = shop("pella", ago(days=8)), shop("older", ago(days=3))
    link = sent(pella, julian)
    on(link, ago(days=1), "shared_download")
    SharedAnswer.objects.create(
        shared_video=link, viewer="w1", answer="yes", answered_at=ago(days=1)
    )
    found = tab()
    assert [one["name"] for one in found["shops"]] == ["Pella", older.email]
    assert found["shops"][0]["day"] == "Yesterday"
    assert said(found["shops"][0]) == [
        ("6:45 PM", "video you emailed", "Opened Ad 1, downloaded, answered “Yes, I'd post it”")
    ]
    assert found["shops"][0]["visits"] == "1 real visit · before that: Dec 22"


@pytest.mark.parametrize(
    ("whole", "on_screen", "told"),
    [
        (56, 9, "56 s · 9 s on screen"),
        (8 * 60, 36, "8 min · 36 s on screen"),
        (18 * 60, 4 * 60, "18 min · 4 on screen"),
    ],
)
def test_a_length_in_seconds_says_so_on_both_numbers(whole: int, on_screen: int, told: str) -> None:
    look = in_the_app.Look(
        NOW, NOW + timedelta(seconds=whole), timedelta(seconds=on_screen), "", frozenset(), True
    )
    assert in_the_app._length(look) == told


def test_a_row_has_at_most_four_lines() -> None:
    busy = shop("busy")
    for start in range(60, 600, 90):
        came(busy, ago(minutes=start), 40)
    row = only()
    assert (len(row["lines"]), row["more"]) == (4, 2)


def test_a_shop_on_now_comes_first_with_what_it_does(julian: User) -> None:
    live, later = shop("live"), shop("later")
    now = datetime.now(UTC)
    open_now = {"last_seen_at": now, "ended_at": None}
    came(live, now - timedelta(minutes=4), 0, **open_now)
    did(live, now - timedelta(minutes=2), "play", **AD)
    # A quick look that goes on, and staff's, are not "on now".
    came(shop("glance"), now - timedelta(seconds=5), 0, **open_now)
    came(later, now - timedelta(minutes=60), 60)
    came(later, now - timedelta(seconds=50), 0, by_staff=True, **open_now)
    rows = in_the_app.everything(now=now)["shops"]
    assert [bool(one["on_now_since"]) for one in rows] == [True, False, False]
    assert rows[0]["name"] == live.email
    assert [(one["tag"], one["words"]) for one in rows[0]["lines"]] == [
        ("now", "Played finished ad 1 to the end"),
        ("this visit so far", "Played finished ad 1"),
    ]


def test_staffs_look_beside_the_shops_changes_nothing_told_of_it() -> None:
    now = datetime.now(UTC)
    first, last, live = shop("first"), shop("last"), shop("live")
    for user, staff_from in ((first, 24), (last, 4)):
        came(user, now - timedelta(minutes=20), 60)
        came(user, now - timedelta(minutes=staff_from), 200, by_staff=True)
    did(last, now - timedelta(minutes=3), "play", **AD)
    open_now = {"last_seen_at": now, "ended_at": None}
    came(live, now - timedelta(minutes=4), 0, **open_now)
    came(live, now - timedelta(minutes=2), 0, by_staff=True, **open_now)
    rows = in_the_app.everything(now=now)["shops"]
    assert [one["name"] for one in rows if one["on_now_since"]] == [live.email]
    for row in rows[1:]:
        [line] = row["lines"]
        assert (line["tag"], line["words"]) == ("1 min", "Only looked")


def test_the_counts_are_shops_and_leave_out_julians_own(julian: User) -> None:
    Mailbox.objects.create(kind=Mailbox.Kind.GMAIL, address="Hi@Inbox.example")
    inbox, marked, other = shop("inbox"), shop("marked"), shop("other")
    OwnAccount.objects.create(user=marked)
    terms, _ = TermsVersion.objects.get_or_create(number=1, defaults={"text": "Terms."})
    CardPage.objects.create(
        user=other, opened_at=ago(minutes=9), price=20, ads_a_month=30, terms_version=terms
    )
    came(other, ago(minutes=9), 60)
    assert staff_looks.own_accounts() == {inbox.pk, marked.pk}
    found = tab()
    assert found["counts"] == {"shops": 1, "finished": 0, "tapped": 1, "saved": 0, "today": 1}
    assert found["shops"][0]["how_far"] == {"words": "Tapped the card button", "money": True}
    assert {one["email"] for one in found["own"]} == {inbox.email, marked.email}


def test_a_browser_that_is_another_shops_too_is_said() -> None:
    pearls, libas = shop("pearls"), shop("libas", ago(days=1))
    came(pearls, ago(days=1, minutes=30), 60, viewer="b1")
    came(libas, ago(days=1), 60, viewer="b1")
    warned = {one["name"]: one["warnings"] for one in tab()["shops"]}
    assert warned == {
        pearls.email: [f"This browser also made {libas.email}'s account (Dec 29, 6:45 PM)"],
        libas.email: [f"This browser also used {pearls.email}'s account (Dec 29, 6:15 PM)"],
    }


def test_shops_that_opened_their_own_link_and_never_started_are_apart() -> None:
    def link(name: str, **given: Any) -> None:
        ShopLink.objects.create(shop_name=name, email=f"hi@{name}.example", **given)

    link("first", opened_at=ago(days=3))
    link("second", opened_at=ago(minutes=5))
    link("unopened")
    link("started", opened_at=ago(days=2), account=shop("started"))
    assert [(one["name"], one["opened"]) for one in tab()["never_started"]] == [
        ("second", "today, 6:40 PM"),
        ("first", "Dec 27, 6:45 PM"),
    ]


def test_what_is_kept_of_an_account_goes_once_something_new_is_recorded() -> None:
    busy = shop("busy", ago(days=9))
    visit = came(busy, ago(minutes=60), 40)
    assert said(only()) == [("5:45 PM", "40 s", "Only looked")]
    with CaptureQueriesContext(connection) as kept:
        assert said(only()) == [("5:45 PM", "40 s", "Only looked")]
    Visit.objects.filter(pk=visit.pk).update(last_seen_at=ago(minutes=58), ended_at=ago(minutes=58))
    with CaptureQueriesContext(connection) as read:
        assert said(only()) == [("5:45 PM", "2 min", "Only looked")]
    assert len(read) > len(kept)
    did(busy, ago(minutes=59), "play", **AD)
    assert said(only()) == [("5:45 PM", "2 min", "Played finished ad 1")]
    # A browser that blocks the app's records leaves no row of this.
    MoreAdsAsk.objects.create(user=busy, asked_at=ago(minutes=58.5))
    assert said(only()) == [("5:45 PM", "2 min", "Played finished ad 1, asked for more ads")]


def test_only_staff_read_it(julian: User) -> None:
    path = "/api/activity/in-the-app/"
    assert signed_in_client(julian).get(path).status_code == 200
    assert signed_in_client(shop("kim")).get(path).status_code == 403
