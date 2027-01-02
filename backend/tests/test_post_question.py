"""The question under a shop's first three finished ads (ticket #1774): "Would you post this
ad?". Which ads are asked about, saving the answer, and how it reads on staff's timeline,
called directly or through the one endpoint."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.core import mail
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts.emails import EmailVideo
from activity import mailed_video, post_question, staff_mail, tasks, timeline
from activity.models import PostAnswer, Row
from adforge import file_store
from chat.models import Attachment, Message, Session
from jobs.models import Job, ProducedItem

from .conftest import a_video, signed_in_client
from .test_activity_reading import (  # noqa: F401
    ad,
    at,
    chat,
    finished,
    recording_began,  # noqa: F401 (a fixture)
    shop,
    staff,
)

pytestmark = pytest.mark.django_db


def offered(user: User, session: Session) -> list[int]:
    return [one["ad"] for one in post_question.offered(user, session)]


def says(
    ad: int, *, watched: bool = False, first: bool = False, again: bool = False
) -> dict[str, object]:
    return {"ad": ad, "watched": watched, "first": first, "watched_again": again}


def played(
    user: User,
    session: Session,
    file: str,
    furthest: float,
    *,
    ended: bool = False,
    start: float = 0.0,
) -> Row:
    """The owner played finished ad 1's file to `furthest` of its 20 seconds."""
    number = int(file.rsplit("ad", 1)[1].split(".")[0])
    return Row.objects.create(
        user=user,
        session=session,
        kind=Row.Kind.PLAY,
        at=at(30),
        play=f"play-{file}-{furthest}",
        details={
            "video": f"/media/{file}",
            "from": start,
            "furthest": furthest,
            "length": 20.0,
            "ended": ended,
            "what": "finished_ad",
            "ad": number,
            "scene": None,
        },
    )


def test_the_first_three_ads_by_picked_time_are_offered_and_a_fourth_is_not() -> None:
    owner = shop()
    first, second = chat(owner, 2, "Ring"), chat(owner, 3, "Mug")
    finished(first, 20, number=1, picked=10)
    finished(second, 21, number=1, picked=5)
    finished(first, 22, number=2, picked=12)
    finished(second, 23, number=2, picked=15)

    assert offered(owner, first) == [1, 2]
    assert offered(owner, second) == [1]


def test_a_dropped_ad_counts_among_the_first_three() -> None:
    owner = shop()
    session = chat(owner, 2)
    for number in (1, 2, 3, 4):
        finished(session, 20 + number, number=number, picked=10 + number)
    Job.with_dropped.filter(session=session, number=1).update(dropped_at=at(40))

    assert offered(owner, session) == [2, 3]


def test_an_ad_still_being_made_is_not_offered_yet() -> None:
    owner = shop()
    session = chat(owner, 2)
    ad(session, 1, picked=10)

    assert offered(owner, session) == []


def test_an_answered_or_closed_ad_is_not_offered_again() -> None:
    owner = shop()
    session = chat(owner, 2)
    for number in (1, 2, 3):
        finished(session, 20 + number, number=number, picked=10 + number)

    post_question.save(owner, session, 1, "yes")
    post_question.save(owner, session, 2, "closed")

    assert offered(owner, session) == [3]


def test_a_new_version_of_an_answered_ad_is_not_offered() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    post_question.save(owner, session, 1, "not_yet", "The music is too loud.")

    finished_again = Job.objects.get(session=session, number=1)
    finished_again.produced.create(kind="finished_ad", file="ads/again.mp4", version=2)

    assert offered(owner, session) == []


def test_staff_and_another_account_are_offered_nothing() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)

    assert offered(staff(), session) == []
    assert offered(shop("other@example.com"), session) == []


def test_watched_follows_a_recorded_play_past_half() -> None:
    owner = shop()
    session = chat(owner, 2)
    one = finished(session, 20, number=1, picked=10)
    two = finished(session, 21, number=2, picked=11)
    three = finished(session, 22, number=3, picked=12)
    played(owner, session, one, 9.9)
    played(owner, session, two, 10.0)
    played(owner, session, three, 3.0, ended=True)

    assert post_question.offered(owner, session) == [
        says(1, first=True),
        says(2, watched=True),
        says(3, watched=True),
    ]


def test_watched_again_takes_a_second_play_past_half() -> None:
    owner = shop()
    session = chat(owner, 2)
    one = finished(session, 20, number=1, picked=10)
    played(owner, session, one, 12.0)
    played(owner, session, one, 9.0)
    # Mark a fix opens its own player where the first one stopped.
    played(owner, session, one, 13.0, start=12.0)
    assert post_question.offered(owner, session) == [says(1, watched=True, first=True)]

    played(owner, session, one, 3.0, ended=True)
    assert post_question.offered(owner, session) == [says(1, watched=True, first=True, again=True)]


def test_only_the_accounts_earliest_picked_ad_is_the_first() -> None:
    owner = shop()
    session, other = chat(owner, 2, "Ring"), chat(owner, 3, "Mug")
    finished(session, 20, number=1, picked=10)
    finished(other, 21, number=1, picked=5)
    assert post_question.offered(owner, session) == [says(1)]
    assert post_question.offered(owner, other) == [says(1, first=True)]

    # Dropped, it is still the first: the next ad doesn't take its place.
    Job.with_dropped.filter(session=other).update(dropped_at=at(40))
    assert post_question.offered(owner, session) == [says(1)]


def test_a_pick_with_no_send_is_kept_and_a_later_send_adds_the_why() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)

    post_question.save(owner, session, 1, "yes")
    post_question.save(owner, session, 1, "not_yet")
    kept = PostAnswer.objects.get()
    assert (kept.answer, kept.why, kept.why_sent_at) == ("not_yet", "", None)
    first_given = kept.answered_at

    post_question.save(owner, session, 1, "not_yet", "x" * 2100)
    kept.refresh_from_db()
    assert kept.answered_at == first_given
    assert kept.why == "x" * 2000
    assert kept.why_sent_at is not None


def test_an_ad_not_offered_or_already_closed_or_sent_is_refused() -> None:
    owner = shop()
    session = chat(owner, 2)
    for number in (1, 2, 3, 4):
        finished(session, 20 + number, number=number, picked=10 + number)
    post_question.save(owner, session, 1, "closed")
    post_question.save(owner, session, 2, "yes", "")

    with pytest.raises(post_question.NotAsked):
        post_question.save(owner, session, 4, "yes")
    with pytest.raises(post_question.NotAsked):
        post_question.save(owner, session, 9, "yes")
    with pytest.raises(post_question.NotAsked):
        post_question.save(shop("other@example.com"), session, 3, "yes")
    with pytest.raises(post_question.AlreadyAnswered):
        post_question.save(owner, session, 1, "yes")
    with pytest.raises(post_question.AlreadyAnswered):
        post_question.save(owner, session, 2, "not_yet", "")


def api(user: User | None = None) -> APIClient:
    return signed_in_client(user)


def test_the_endpoint_lists_and_saves_and_never_touches_the_chat() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=11)
    messages_before = Message.objects.filter(session=session).count()
    address = f"/api/sessions/{session.pk}/post-question/"

    listed = api(owner).get(address)
    assert listed.status_code == 200
    assert listed.json() == {
        "ads": [says(1, first=True), says(2)],
    }
    played(owner, session, "ad1.mp4", 10.0)

    saved = api(owner).post(address, {"ad": 1, "answer": "yes", "why": "Clear."}, format="json")
    assert saved.status_code == 204
    assert api(owner).get(address).json() == {
        "ads": [says(2)],
    }
    assert api(owner).post(address, {"ad": 1, "answer": "yes"}, format="json").status_code == 409
    assert api(owner).post(address, {"ad": 7, "answer": "yes"}, format="json").status_code == 404
    assert api(owner).post(address, {"ad": 2, "answer": "maybe"}, format="json").status_code == 400
    assert Message.objects.filter(session=session).count() == messages_before


def test_the_endpoint_gives_staff_and_other_accounts_nothing() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    address = f"/api/sessions/{session.pk}/post-question/"
    reader = staff()

    assert api(reader).get(address).json() == {"ads": []}
    assert api(shop("other@example.com")).get(address).json() == {"ads": []}
    refused = api(reader).post(address, {"ad": 1, "answer": "yes"}, format="json")
    assert refused.status_code == 404


def test_the_timeline_shows_an_answer_with_its_why_and_a_close() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=11)
    post_question.save(owner, session, 1, "not_yet", "The music is too loud.")
    post_question.save(owner, session, 2, "closed")
    PostAnswer.objects.filter(job__number=1).update(answered_at=at(40))
    PostAnswer.objects.filter(job__number=2).update(answered_at=at(41))

    rows = timeline.person_timeline(owner)["rows"]
    ours = [row for row in rows if row["kind"].startswith("post_")]

    assert [(row["kind"], row["by"], row["label"], row["text"]) for row in ours] == [
        (
            "post_answer",
            "owner",
            "Answered “Would you post this ad?” for ad 1: Not yet",
            "The music is too loud.",
        ),
        (
            "post_question_closed",
            "owner",
            "Closed “Would you post this ad?” for ad 2 without answering",
            None,
        ),
    ]
    assert ours[0]["at"] == at(40)
    assert ours[0]["session"]["id"] == str(session.pk)


def test_mail_is_due_for_a_sent_why_or_a_pick_ten_minutes_old() -> None:
    owner = shop()
    session = chat(owner, 2)
    for number in (1, 2, 3):
        finished(session, 20 + number, number=number, picked=10 + number)
    post_question.save(owner, session, 1, "yes", "")
    post_question.save(owner, session, 2, "not_yet")
    post_question.save(owner, session, 3, "closed")
    now = PostAnswer.objects.get(job__number=2).answered_at

    assert [one.job.number for one in post_question.due_to_mail(now)] == [1]
    later = now + timedelta(minutes=10)
    assert [one.job.number for one in post_question.due_to_mail(later)] == [1, 2]


@pytest.fixture
def staff_inbox(settings: Settings) -> None:
    settings.PUBLIC_APP_URL = "https://app.example.com"
    settings.ACTIVITY_ALERTS = True
    User.objects.create_user(
        username="founder@example.com", email="founder@example.com", is_staff=True
    )


def mailed(minutes: float) -> list[mail.EmailMessage]:
    """Runs the minute task at `minutes`; the Post question emails it sent."""
    before = len(mail.outbox)
    tasks.mail_staff_about_shops(now=at(minutes))
    return [one for one in mail.outbox[before:] if "would post" in one.subject]


def answered(
    owner: User, session: Session, ad: int, answer: str, minutes: float, why: str | None = None
) -> None:
    post_question.save(owner, session, ad, answer, why)
    PostAnswer.objects.filter(job__session=session, job__number=ad).update(
        answered_at=at(minutes), why_sent_at=at(minutes) if why is not None else None
    )


@pytest.mark.usefixtures("staff_inbox")
def test_staff_get_one_email_per_ad_when_the_why_is_sent() -> None:
    mailed(0)  # The first run, before anything was answered.
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=11)
    shown = Attachment.objects.get(message__session=session, file__endswith="ad1.mp4")
    Attachment.objects.filter(pk=shown.pk).update(ad=1)
    file_store.keep_as(shown.file, a_video(90, 160, sound=True))
    answered(owner, session, 1, "not_yet", 40, why="The music is too loud.")
    answered(owner, session, 2, "yes", 41, why="")

    sent = mailed(42)

    assert [one.subject for one in sent] == [
        "shop@example.com would post ad 1: Not yet",
        "shop@example.com would post ad 2: Yes",
    ]
    assert "The music is too loud." in sent[0].body
    assert "Dec 10, 4:40 AM PT" in sent[0].body
    assert "Where it stands: 2 ads made" in sent[0].body
    assert f"https://app.example.com/activity/{owner.pk}" in sent[0].body
    assert f"https://app.example.com/chats/{session.pk}" in sent[0].body
    names = [part.get_filename() for part in sent[0].message().iter_attachments()]
    assert names == ["still.jpg", "Ad 1.mp4"]
    assert "They wrote nothing" in sent[1].body
    assert mailed(43) == []


@pytest.mark.usefixtures("staff_inbox")
def test_a_pick_with_no_send_is_mailed_ten_minutes_later_and_a_close_never() -> None:
    mailed(0)
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    finished(session, 21, number=2, picked=11)
    answered(owner, session, 1, "yes", 40)
    answered(owner, session, 2, "closed", 40)

    assert mailed(49) == []
    sent = mailed(50)
    assert [one.subject for one in sent] == ["shop@example.com would post ad 1: Yes"]
    assert mailed(60) == []


@pytest.mark.usefixtures("staff_inbox")
def test_answers_already_past_on_the_first_run_are_not_mailed() -> None:
    owner = shop()
    session = chat(owner, 2)
    finished(session, 20, number=1, picked=10)
    answered(owner, session, 1, "yes", 40, why="Good.")

    assert mailed(41) == []
    assert mailed(42) == []


@pytest.mark.usefixtures("staff_inbox")
def test_the_email_carries_the_version_they_answered_about_not_a_later_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = shop()
    session = chat(owner, 2)
    first = finished(session, 20, number=1, picked=10)
    finished(session, 45, number=2, picked=11)
    ads = Job.objects.filter(session=session)
    ProducedItem.objects.filter(job__number=2).update(job=ads.get(number=1), version=2)
    answered(owner, session, 1, "not_yet", 40)
    monkeypatch.setattr(mailed_video, "of", lambda video: EmailVideo(video.file, None, b""))

    video = staff_mail._video(PostAnswer.objects.get())
    assert video is not None and video.name == first
