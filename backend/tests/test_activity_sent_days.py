"""Staff's By day tab (activity/sent_days.py): the videos sent on each Pacific day, and what each
shop did with that day's. Each case is a made-up shop, read by calling the function directly.
Times are minutes after noon on Wed Dec 16, Pacific time (`at`)."""

from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext

from activity import sent_days, staff_looks
from activity.models import Row
from activity.shops import Everything
from chat.models import Session, SharedVideo
from outreach.models import Draft, Mailbox

from .conftest import signed_in_client
from .test_activity_shops import (
    LAPTOP,
    OPENED,
    account,
    answered,
    at,
    did,
    on_its_site,
    played,
    thread,
    video,
)
from .test_activity_shops import julian as julian

pytestmark = pytest.mark.django_db

A_DAY = 24 * 60


def read() -> dict[str, Any]:
    return sent_days.by_day("https://app.example/")


def days() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = read()["days"]
    return found


def only_row(group: str = "opened") -> dict[str, Any]:
    (day,) = days()
    (row,) = day[group]
    return dict(row)


def test_a_video_is_on_the_pacific_day_its_first_email_went_out(julian: User) -> None:
    of = thread()
    link = video(julian, of, sent=11 * 60)  # 11 PM on Dec 16, already Dec 17 in UTC.
    of.messages.create(
        external_id="again", sender="julian", text=f"/watch/{link.token}", at=at(A_DAY)
    )
    video(julian, thread("Fern", "mia@fern.example"), sent=A_DAY)

    assert [(day["day"], day["name"], day["counts"]["sent"]) for day in days()] == [
        ("2026-12-17", "Thu Dec 17", 1),
        ("2026-12-16", "Wed Dec 16", 1),
    ]


def test_a_shop_sent_videos_on_two_days_is_on_both_with_only_that_days(julian: User) -> None:
    of = thread()
    first = video(julian, of, ad=1, sent=2)
    video(julian, of, ad=2, sent=2)
    video(julian, of, ad=3, sent=A_DAY)
    played(first, 20, ended=True)
    did(Row.Kind.SHARED_DOWNLOAD, first, 5)
    answered(first)

    new, old = days()

    assert old["counts"] == {
        "sent": 1,
        "opened": 1,
        "watched": 1,
        "end": 1,
        "pressed_download": 1,
        "answered": 1,
        "started_after": 0,
    }
    assert new["counts"] == dict.fromkeys(old["counts"], 0) | {"sent": 1}
    assert (old["opened"][0]["nth"], new["not_opened"][0]["nth"]) == (1, 2)
    assert [one["name"] for one in old["opened"][0]["links"]] == ["Ad 1", "Ad 2"]
    assert old["opened"][0]["did"] == {
        "words": "Watched to the end",
        "furthest": None,
        "length": None,
        "warn": False,
        "more": ["1 of 2 videos", "answered “Yes, I'd post it”", "downloaded"],
    }


def test_a_row_says_what_the_shop_did_and_how_long_after_the_email(julian: User) -> None:
    Mailbox.objects.create(kind=Mailbox.Kind.GMAIL, address="julian.p@gmail.com")
    link = video(julian, thread(box=Mailbox.Kind.GMAIL))
    did(OPENED, link, 70)
    played(link, 9, 71)
    did(OPENED, link, 80, LAPTOP, device="computer")
    did(Row.Kind.SHARED_ASKED, link, 81, LAPTOP)
    did(Row.Kind.SHARED_LOCKED, link, 82, LAPTOP)
    did(Row.Kind.SHARED_CARD, link, 83, LAPTOP)

    row = only_row()

    assert row["sent"] == "12:02 PM · Gmail · julian.p"
    assert row["did"] == {
        "words": "Watched 0:09 of 0:20",
        "furthest": 9,
        "length": 20,
        "warn": False,
        "more": ["2 people", "saw the question, didn't answer", "pressed Download, no card"],
    }
    assert row["first_open"] == {
        "at": "1:10 PM",
        "after": "1 h 8 min after",
        "more": ["on a phone and a computer", "opened 2 times"],
    }
    assert row["app"] == {"words": "Not in the app", "bold": "", "after": ""}
    assert row["thread"] == "https://mail.example/t"
    assert row["links"] == [{"name": "Ad 1", "page": f"https://app.example/watch/{link.token}"}]


@pytest.mark.parametrize(
    ("opened", "when", "after"),
    [
        (2.5, "12:02 PM", "under a minute after"),
        (2 + 10.9, "12:12 PM", "10 min after"),
        (A_DAY + 2, "Dec 17, 12:02 PM", "1 d after"),
        (1, "12:01 PM", "before this email"),
    ],
)
def test_the_first_open_names_its_day_only_when_it_is_another(
    julian: User, opened: float, when: str, after: str
) -> None:
    did(OPENED, video(julian, thread()), opened)
    first = only_row()["first_open"]
    assert (first["at"], first["after"]) == (when, after)


def test_a_video_that_never_started_says_so(julian: User) -> None:
    link = video(julian, thread())
    did(OPENED, link, 3)
    assert only_row()["did"]["words"] == "Opened, didn't press play"
    did(Row.Kind.SHARED_PRESSED, link, 4, page="p1")
    said = only_row()["did"]
    assert (said["words"], said["warn"]) == ("Pressed play on Ad 1, but it never started", True)
    # Once it played, that is what counts, and a later failure is told beside it.
    played(link, 9, 5, page="p2")
    did(Row.Kind.SHARED_PRESSED, link, 6, page="p3")
    said = only_row()["did"]
    assert (said["words"], said["warn"]) == ("Watched 0:09 of 0:20", False)
    assert "Pressed play on Ad 1, but it never started" in said["more"]


def test_a_second_video_the_same_day_is_told_by_its_own_email(julian: User) -> None:
    of = thread()
    first = video(julian, of, ad=1, sent=2)
    text = f"/watch/{first.token}"
    Draft.objects.create(
        thread=of,
        kind=Draft.Kind.VIDEO_READY,
        state=Draft.State.SENT,
        sends=[{"text": text, "at": at(2).isoformat()}],
    )
    did(OPENED, video(julian, of, ad=2, sent=200), 205)
    row = only_row()
    assert (row["typed_by_hand"], row["first_open"]["after"]) == (True, "5 min after")


def test_a_thread_that_comes_in_while_the_page_is_read_waits_for_the_next(julian: User) -> None:
    video(julian, thread())
    found = Everything()
    found.threads.clear()
    assert sent_days._by_day(found) == {}


def test_words_of_their_own_are_the_answer(julian: User) -> None:
    link = video(julian, thread())
    answered(link, "Can the logo be bigger?")
    assert only_row()["did"]["more"] == [
        "answered “Yes, I'd post it” and wrote “Can the logo be bigger?”"
    ]
    link.answers.update(answer="own_words")
    assert only_row()["did"]["more"] == ["answered “Can the logo be bigger?”"]


def test_the_furthest_come_first_and_then_who_opened_first(julian: User) -> None:
    def sent(name: str) -> SharedVideo:
        link: SharedVideo = video(julian, thread(name, f"hi@{name}.example"))
        did(OPENED, link, 30)
        return link

    sent("only-opened")
    played(sent("part-late"), 5, 31)
    early = sent("part-early")
    did(OPENED, early, 20)
    played(early, 4, 32)
    played(sent("end"), 20, 33)
    did(Row.Kind.SHARED_LOCKED, sent("pressed"), 34)
    answered(sent("answered"))

    assert [row["name"] for row in days()[0]["opened"]] == [
        *("answered", "pressed", "end", "part-early", "part-late", "only-opened"),
    ]


def test_an_account_made_after_the_email_started_in_the_app_after(julian: User) -> None:
    link = video(julian, thread())
    did(OPENED, link, 3)
    tom = account("tom@oakridge.example")
    User.objects.filter(pk=tom.pk).update(date_joined=at(2 + 125))

    assert days()[0]["counts"]["started_after"] == 1
    assert only_row()["app"] == {
        "words": "Started in the app 2 h 5 min after · stopped at ",
        "bold": "Signed up",
        "after": "",
    }
    User.objects.filter(pk=tom.pk).update(date_joined=at(1))
    assert days()[0]["counts"]["started_after"] == 0
    assert only_row()["app"] == {
        "words": "In the app · stopped at ",
        "bold": "Signed up",
        "after": "not since this email",
    }


def test_shops_that_did_not_open_it_are_told_shortly_those_in_the_app_first(julian: User) -> None:
    video(julian, thread("Late", "a@late.example"), sent=9)
    video(julian, thread("Early", "a@early.example"), sent=8)
    video(julian, thread("In", "a@in.example"), sent=10)
    User.objects.filter(pk=account("a@in.example").pk).update(date_joined=at(1))

    (day,) = days()

    assert [row["name"] for row in day["not_opened"]] == ["In", "Early", "Late"]
    assert day["not_opened"][0]["app"]["bold"] == "Signed up"
    assert day["not_opened"][1]["app"] is None
    assert day["not_opened"][1]["sent"] == "12:08 PM · Instantly"


def test_an_email_no_draft_sent_was_typed_by_hand(julian: User) -> None:
    of = thread()
    link = video(julian, of, sent=20)
    said = f"https://app.example/watch/{link.token}"
    assert only_row("not_opened")["typed_by_hand"] is True

    # A later follow-up with the same link doesn't take the first email over.
    draft = Draft.objects.create(
        thread=of,
        kind=Draft.Kind.VIDEO_READY,
        state=Draft.State.SENT,
        text=said,
        sends=[{"text": said, "at": at(30).isoformat()}],
    )
    assert only_row("not_opened")["typed_by_hand"] is True
    # A Send is noted by our clock, a little after the email's own time.
    draft.sends[0]["at"] = at(21).isoformat()
    draft.save()
    assert only_row("not_opened")["typed_by_hand"] is False
    # One from before each Send was kept.
    Draft.objects.update(sends=[], made_at=at(15))
    assert only_row("not_opened")["typed_by_hand"] is False


def test_staffs_own_looks_count_nowhere(julian: User) -> None:
    staff_looks.hide(did(OPENED, video(julian, thread()), 3), julian, True)
    assert days()[0]["counts"]["opened"] == 0


def test_a_day_before_opens_were_recorded_says_so(julian: User) -> None:
    video(julian, thread(), sent=2)
    video(julian, thread("Old", "a@old.example"), sent=-A_DAY)
    new, old = days()
    assert (new["note"], old["note"]) == ("", "Opens were not recorded before Dec 16.")


def test_links_with_no_email_found_are_on_no_day(julian: User) -> None:
    of = thread()
    session = on_its_site(julian)
    video(julian, session=session, ad=1)
    video(julian, session=session, ad=2)
    drafted = video(julian, session=session, ad=3)
    Draft.objects.create(
        thread=of,
        kind=Draft.Kind.VIDEO_READY,
        videos=[{"file": "ads/3.mp4", "link": f"https://app.example/watch/{drafted.token}"}],
    )
    did(OPENED, video(julian, made=A_DAY), A_DAY + 1)
    video(julian, made=-A_DAY)
    # A chat of no shop: staff looked at an ad that still waits in a draft, before or beside one
    # that was opened.
    other = thread("Fern", "mia@fern.example")
    for made, shown_too in ((-2 * A_DAY, False), (-3 * A_DAY, True)):
        session = Session.objects.create(owner=julian, name="Vase")
        waits = video(julian, session=session, ad=1, made=made)
        file = waits.attachment.file
        Draft.objects.create(
            thread=other,
            kind=Draft.Kind.VIDEO_READY,
            state=Draft.State.SKIPPED,
            text=f"https://app.example/watch/{waits.token}",
            videos=[{"file": file, "link": f"https://app.example/watch/{waits.token}"}],
        )
        staff_looks.hide(did(OPENED, waits, 3, LAPTOP), julian, True)
        if shown_too:
            did(OPENED, video(julian, session=session, ad=2, made=made), 4)

    found = read()

    assert (found["days"], found["no_email"]["videos"]) == ([], 5)
    assert found["no_email"]["shops"] == [
        {"name": "Chat “Glazed planter”", "made": "Dec 17", "videos": 1, "opened": 1},
        {"name": "Oakridge Boards", "made": "Dec 16", "videos": 2, "opened": 0},
        {"name": "Chat “Glazed planter”", "made": "Dec 15", "videos": 1, "opened": 0},
        {"name": "Chat “Vase”", "made": "Dec 13", "videos": 1, "opened": 1},
    ]


def test_more_shops_ask_the_database_no_more(julian: User) -> None:
    def a_shop(name: str) -> None:
        link = video(julian, thread(name, f"hi@{name}.example"))
        played(link, 9)
        answered(link)
        account(f"hi@{name}.example")
        video(julian, thread(f"{name}2", f"hi@{name}2.example"))
        video(julian)

    def asked() -> int:
        with CaptureQueriesContext(connection) as made:
            read()
        return len(made)

    a_shop("one")
    before = asked()
    a_shop("two")
    a_shop("three")
    assert asked() == before


def test_only_staff_read_the_days(julian: User) -> None:
    path = "/api/activity/shops/days/"
    assert signed_in_client(julian).get(path).status_code == 200
    assert signed_in_client(account("kim@else.example")).get(path).status_code == 403
