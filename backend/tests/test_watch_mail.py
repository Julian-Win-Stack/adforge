"""Watch emails (spec #1971, ticket #1973): one email to staff shortly after someone watches
a shared video, read by the minute task from the rows the watch page left."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.utils import timezone
from pytest_django import Settings

from activity import stuck_alerts, tasks, watch_mail
from activity.models import Mailed, Row, StaffViewer
from chat import messages
from chat.models import Attachment, Message, Session, SharedVideo

pytestmark = pytest.mark.django_db

START = datetime(2026, 12, 20, 18, 0, tzinfo=UTC)  # 10:00 AM PT
VIEWER = "4b0c6f0e-7d1a-4f0e-9a51-2f7c3e1d9a10"


@pytest.fixture(autouse=True)
def staff_inbox(settings: Settings) -> None:
    settings.PUBLIC_APP_URL = "https://app.example.com"
    settings.ACTIVITY_ALERTS = True
    User.objects.create_user("julian@example.com", "julian@example.com", is_staff=True)


def at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


def run(minutes: float) -> list[mail.EmailMessage]:
    before = len(mail.outbox)
    tasks.mail_staff_when_shared_videos_are_watched(now=at(minutes))
    return list(mail.outbox[before:])


def shipped() -> None:
    assert run(-1000) == []


def chat(owner: User | None = None, name: str = "Rogue Wave · hello@shop.test") -> Session:
    owner = owner or User.objects.create_user("shop@example.com", "shop@example.com")
    return Session.objects.create(owner=owner, name=name)


def link(session: Session, ad: int) -> SharedVideo:
    message = messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here is your ad.",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, f"ads/ad{ad}.mp4")],
    )
    Attachment.objects.filter(message=message).update(ad=ad)
    return SharedVideo.objects.create(attachment=message.attachments.get())


def seen(
    shared: SharedVideo, kind: Row.Kind, minutes: float, *, viewer: str = VIEWER, **more: Any
) -> Row:
    details = {"device": "phone", "browser": "Safari"} | more.pop("details", {})
    return Row.objects.create(
        kind=kind,
        at=at(minutes),
        shared_video=shared,
        session_id=shared.attachment.message.session_id,
        viewer=viewer,
        details=details,
        **more,
    )


def played(shared: SharedVideo, minutes: float, page: str = "p1", **more: Any) -> Row:
    return seen(
        shared,
        Row.Kind.SHARED_PLAY,
        minutes,
        page=page,
        play=f"{page}-{shared.pk}-{minutes}",
        details={"furthest": 22.0, "length": 22.0, "ended": True},
        **more,
    )


def test_two_ads_played_a_minute_apart_make_one_email_two_minutes_after_the_last() -> None:
    shipped()
    session = chat()
    one, two = link(session, 1), link(session, 2)
    seen(one, Row.Kind.SHARED_OPENED, 0)
    played(one, 0.1)
    seen(two, Row.Kind.SHARED_OPENED, 1)
    played(two, 1.1, page="p2")

    assert run(2) == []
    sent = run(3.2)

    assert [str(email.subject) for email in sent] == ["Watched: Rogue Wave · hello@shop.test"]
    body = str(sent[0].body)
    assert "Person 1 (first visit):" in body
    end = "played to 0:22 of 0:22, to the end, on a phone in Safari"
    assert f"Dec 20, 10:00 AM PT: Ad 1, {end}" in body
    assert f"Dec 20, 10:01 AM PT: Ad 2, {end}" in body
    assert f"https://app.example.com/chats/{session.pk}" in body
    assert "https://app.example.com/activity" in body
    assert run(10) == []


def test_a_download_with_no_play_mails_and_opens_alone_never_do() -> None:
    shipped()
    one = link(chat(), 1)
    seen(one, Row.Kind.SHARED_OPENED, 0)
    other = link(chat(User.objects.create_user("b@example.com"), name="Opened only"), 1)
    seen(other, Row.Kind.SHARED_OPENED, 0, viewer="someone-else")
    seen(one, Row.Kind.SHARED_DOWNLOAD, 0.5)

    sent = run(5)

    assert len(sent) == 1
    assert "Ad 1, downloaded" in str(sent[0].body)
    assert run(30) == []


def test_a_press_with_no_play_is_listed_as_never_started_and_one_with_a_play_as_the_play() -> None:
    shipped()
    session = chat()
    one, two = link(session, 1), link(session, 2)
    seen(one, Row.Kind.SHARED_PRESSED, 0, page="p1")
    played(one, 0.1, page="p1")
    seen(two, Row.Kind.SHARED_PRESSED, 1, page="p2")
    seen(two, Row.Kind.SHARED_FAILED, 1.1, page="p2", details={"error": 4})

    body = str(run(4)[0].body)

    assert "Ad 1, pressed play" not in body
    assert "Ad 1, played to 0:22 of 0:22, to the end" in body
    assert "Ad 2, pressed play, but it never started" in body
    assert "Ad 2, the video wouldn't load" in body


def test_the_question_seen_mails_nothing() -> None:
    shipped()
    seen(link(chat(), 1), Row.Kind.SHARED_ASKED, 0)

    assert run(30) == []


def test_a_step_in_the_feedback_box_neither_starts_the_email_nor_holds_it_back() -> None:
    shipped()
    one = link(chat(), 1)
    seen(one, Row.Kind.SHARED_ASKED, 0, details={"step": "opened"})
    assert run(30) == []

    played(one, 40)
    seen(one, Row.Kind.SHARED_ASKED, 41.9, details={"step": "watch_again"})
    (sent,) = run(42.1)
    assert "Watch again" not in str(sent.body)


def test_a_look_at_the_offer_neither_starts_the_email_nor_holds_it_back() -> None:
    shipped()
    one = link(chat(), 1)
    seen(one, Row.Kind.SHARED_OFFER, 0, details={"where": "sent_ad"})
    assert run(30) == []

    played(one, 40)
    seen(one, Row.Kind.SHARED_OFFER, 41.9, details={"where": "sent_ad"})
    assert len(run(42.1)) == 1


def test_a_long_sitting_mails_after_10_minutes_and_a_later_play_makes_a_new_email() -> None:
    shipped()
    session = chat()
    one = link(session, 1)
    played(one, 0)
    for minute in range(1, 11):
        seen(one, Row.Kind.SHARED_OPENED, minute)

    assert len(run(10)) == 1
    played(one, 20, page="p9")
    later = run(23)

    assert len(later) == 1
    body = str(later[0].body)
    assert "10:20 AM PT" in body and "10:00 AM PT" not in body


def test_a_chat_owned_by_staff_is_covered_and_a_hidden_chat_is_not() -> None:
    shipped()
    staff_chat = chat(User.objects.get(username="julian@example.com"), name="Outreach")
    played(link(staff_chat, 1), 0)
    hidden = chat(name="Gone")
    played(link(hidden, 1), 0)
    Session.objects.filter(pk=hidden.pk).update(deleted_at=timezone.now())

    assert [str(email.subject) for email in run(5)] == ["Watched: Outreach"]


def test_staff_rows_and_rows_hidden_before_their_email_never_mail() -> None:
    shipped()
    session = chat()
    one = link(session, 1)
    mine = played(one, 0)
    played(one, 0.5, viewer="staff-phone", page="p2")
    StaffViewer.objects.create(viewer="staff-phone")
    Row.objects.filter(pk=mine.pk).update(hidden_at=at(1))

    assert run(5) == []


def test_a_locked_download_and_the_card_page_mail_from_the_first_run_on() -> None:
    ad = link(chat(), 1)
    seen(ad, Row.Kind.SHARED_LOCKED, -1001)
    shipped()
    seen(ad, Row.Kind.SHARED_LOCKED, 0)
    seen(ad, Row.Kind.SHARED_CARD, 1)
    [sent] = run(4)
    assert "10:00 AM PT: Ad 1, pressed Download, asked for a card" in sent.body
    assert "10:01 AM PT: Ad 1, opened the card page" in sent.body
    assert sent.body.count("asked for a card") == 1


def test_came_back_names_when_the_person_first_opened() -> None:
    shipped()
    one = link(chat(), 1)
    seen(one, Row.Kind.SHARED_OPENED, -120)
    played(one, 0)

    body = str(run(3)[0].body)

    assert "Person 1 (came back, first opened Dec 20, 8:00 AM PT)" in body


def test_switched_off_marks_without_sending(settings: Settings) -> None:
    shipped()
    played(link(chat(), 1), 0)
    settings.ACTIVITY_ALERTS = False

    assert run(5) == []
    assert Mailed.objects.get(kind=watch_mail.WATCHED).sent is False
    settings.ACTIVITY_ALERTS = True
    assert run(6) == []


def test_at_most_20_a_pacific_day_apart_from_the_stuck_alerts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    shipped()
    for number in range(20):
        stuck_alerts.send(None, stuck_alerts.MAIL, str(number), subject="s", lines=[], now=at(0))
    for number in range(21):
        owner = User.objects.create_user(f"shop{number}@example.com")
        played(link(chat(owner, name=f"Shop {number}"), 1), 0)

    with caplog.at_level(logging.ERROR, logger="activity.watch_mail"):
        sent = run(5)

    assert len(sent) == 20
    assert "watch emails went already" in caplog.text
    assert run(6) == []


def test_the_first_run_marks_every_row_already_there_and_old_rows_never_mail() -> None:
    one = link(chat(), 1)
    played(one, 0)
    assert run(0.5) == []  # The first run, before the row is due.
    assert run(5) == []

    old = link(chat(User.objects.create_user("old@example.com"), name="Old"), 1)
    played(old, -25 * 60)
    assert run(6) == []


def test_a_play_still_reporting_waits_until_its_reports_stop() -> None:
    shipped()
    one = link(chat(), 1)
    row = played(one, 0)
    Row.objects.filter(pk=row.pk).update(
        details=row.details | {"furthest": 10.0, "ended": False, "reported": at(3).isoformat()}
    )

    assert run(4) == []
    Row.objects.filter(pk=row.pk).update(
        details=row.details | {"furthest": 22.0, "reported": at(4.5).isoformat()}
    )
    sent = run(7)

    assert len(sent) == 1
    assert "played to 0:22 of 0:22, to the end" in str(sent[0].body)


def test_a_play_that_never_started_and_a_stay_never_mail_by_themselves() -> None:
    shared = link(chat(), 1)
    seen(shared, Row.Kind.SHARED_PLAY, 1, details={"started": False})
    seen(shared, Row.Kind.SHARED_STAY, 1)
    seen(shared, Row.Kind.SHARED_CLICK, 1)

    assert run(20) == []
