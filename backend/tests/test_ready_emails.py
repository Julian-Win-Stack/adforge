"""The email to a shop owner when the ads they picked are ready (spec #1787, ticket #1789).
Direct calls of the minute task with rows made in the database and Django's test mailbox."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import emails, founding_offer
from accounts.auth import MACHINE_USERNAME
from activity import tasks, timeline
from activity.models import Mailed, Visit
from chat.ads_wait import ads_wait
from chat.models import Attachment, Message, Session, SharedVideo
from jobs import notices
from jobs.models import Job, ProducedItem, Product
from outreach.models import ShopLink

pytestmark = pytest.mark.django_db

START = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
IDEA = {"idea": {"title": "The first sip"}}


@pytest.fixture(autouse=True)
def ready_emails(settings: Settings) -> None:
    settings.PUBLIC_APP_URL = "https://app.example.com/"
    settings.READY_EMAILS = True
    settings.ACTIVITY_RECORDING = True


def at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


def run(minutes: float) -> list[mail.EmailMessage]:
    """Runs the task at `minutes`; the emails it sent."""
    before = len(mail.outbox)
    tasks.mail_owners_ads_ready(now=at(minutes))
    return list(mail.outbox[before:])


def shipped() -> None:
    """The first run, before any of the test's rounds."""
    assert run(-1000) == []


def owner(email: str = "shop@example.com", **more: Any) -> User:
    return User.objects.create_user(username=email, email=email, **more)


def chat(user: User | None, name: str = "Mug") -> Session:
    session = Session.objects.create(owner=user, name="Mug")
    Product.objects.create(
        session=session, product_url="https://shop.example.com/mug", product_name=name
    )
    return session


def picked(session: Session, minutes: float, *, count: int = 1) -> list[Job]:
    """`count` ads picked at `minutes`."""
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


def finished(job: Job, minutes: float, *, shown: float | None = None) -> None:
    """A finished video of `job` at `minutes`, which the chat shows then or at `shown`."""
    made(job, minutes)
    show(job, minutes if shown is None else shown)


def show(job: Job, minutes: float) -> None:
    """The agent shows the ad's newest finished video in the chat."""
    video = job.produced.order_by("-version").first()
    assert video is not None
    assert job.session is not None
    newest = job.session.messages.order_by("-seq").first()
    message = Message.objects.create(
        session=job.session, seq=newest.seq + 1 if newest else 1, role=Message.Role.AGENT
    )
    Message.objects.filter(pk=message.pk).update(created_at=at(minutes))
    Attachment.objects.create(
        message=message,
        position=1,
        kind=Attachment.Kind.VIDEO,
        file=video.file,
        ad=job.number,
    )


def watch(job: Job) -> str:
    """The one watch link of the ad's newest shown video."""
    link = SharedVideo.objects.filter(
        attachment__message__session=job.session, attachment__ad=job.number
    ).latest("pk")
    return f"https://app.example.com/watch/{link.token}"


def made(job: Job, minutes: float) -> None:
    version = ProducedItem.objects.filter(job=job, kind=ProducedItem.Kind.FINISHED_AD).count() + 1
    video = ProducedItem.objects.create(
        job=job,
        kind=ProducedItem.Kind.FINISHED_AD,
        version=version,
        file=f"{job.pk}/ad-{version}.mp4",
    )
    ProducedItem.objects.filter(pk=video.pk).update(created_at=at(minutes))


def on_the_app(user: User, since: float, seen: float) -> Visit:
    return Visit.objects.create(
        user=user,
        page=f"page-{since}",
        started_at=at(since),
        last_seen_at=at(seen),
        device="computer",
        browser="Chrome",
    )


def test_one_ad_sends_one_email_with_its_words_and_link() -> None:
    shipped()
    session = chat(owner())
    [ad] = picked(session, 0)

    assert run(10) == []
    finished(ad, 12)
    [sent] = run(12.5)

    assert sent.to == ["shop@example.com"]
    assert sent.subject == "Your video ad is ready"
    link = f"https://app.example.com/chats/{session.pk}"
    video = watch(ad)
    assert sent.body == (
        "Your video ad for Mug is ready.\n\n"
        f"Watch your ad: {video}\n\n"
        f"Want something changed? Tell the agent in the chat: {link}\n"
    )
    [(html, kind)] = sent.alternatives  # type: ignore[attr-defined]
    assert kind == "text/html"
    assert f'<a href="{video}"' in html
    assert ">Watch your ad</a>" in html
    assert f'Want something changed? <a href="{link}">Tell the agent in the chat</a>.' in html
    assert run(13) == []


def test_three_ads_send_once_only_when_the_last_is_finished() -> None:
    shipped()
    session = chat(owner())
    first, second, third = picked(session, 0, count=3)
    finished(first, 20)
    finished(second, 21)

    assert run(22) == []
    finished(third, 23)
    [sent] = run(23.5)

    assert sent.subject == "Your 3 video ads are ready"
    assert sent.body.startswith(
        "Your 3 video ads for Mug are ready.\n\n"
        f"Watch ad 1: {watch(first)}\nWatch ad 2: {watch(second)}\nWatch ad 3: {watch(third)}\n\n"
    )
    assert run(24) == []


def test_the_email_waits_until_the_chat_shows_the_video() -> None:
    shipped()
    [ad] = picked(chat(owner()), 0)
    made(ad, 10)
    assert run(11) == []
    made(ad, 85)  # The agent made it again before showing any.
    assert run(86) == []

    show(ad, 87)
    [sent] = run(87.5)
    assert watch(ad) in sent.body


def test_an_owner_who_left_before_the_chat_showed_the_video_is_emailed() -> None:
    shipped()
    user = owner()
    [ad] = picked(chat(user), 0)
    visit = on_the_app(user, 9, 10.5)
    made(ad, 10)
    assert run(11) == []

    Visit.objects.filter(pk=visit.pk).update(ended_at=at(11.5), last_seen_at=at(11.5))
    show(ad, 12)
    assert len(run(12.5)) == 1


def test_the_app_making_the_link_is_not_the_shop_sharing_its_ad() -> None:
    shipped()
    user = owner()
    session = chat(user)
    [ad] = picked(session, 0)
    finished(ad, 10)
    run(11)

    assert SharedVideo.objects.get().made_by is None
    (person,) = timeline.people([user])
    assert {step.key: step.at for step in person.steps}["took_it"] is None


def test_a_link_the_video_already_has_is_used() -> None:
    shipped()
    user = owner()
    [ad] = picked(chat(user), 0)
    finished(ad, 10)
    had = SharedVideo.objects.create(attachment=Attachment.objects.get(), made_by=user)

    [sent] = run(11)
    assert f"/watch/{had.token}\n" in sent.body
    assert SharedVideo.objects.count() == 1


@pytest.mark.parametrize(
    ("change", "carried"),
    [
        ({}, True),
        ({"email_typed": True}, False),  # Maybe a stranger's: it would sign them in.
        ({"switched_off_at": START}, False),
        ({"email": "before@example.com"}, False),
    ],
)
def test_the_chat_is_opened_by_the_shops_own_link(change: dict[str, Any], carried: bool) -> None:
    shipped()
    user = owner()
    link = ShopLink.objects.create(
        **{"shop_name": "Mug shop", "email": user.email, "account": user, **change}
    )
    session = chat(user)
    [ad] = picked(session, 0)
    finished(ad, 10)

    [sent] = run(11)
    way_back = f"start/{link.token}" if carried else f"chats/{session.pk}"
    assert sent.body.endswith(f"Tell the agent in the chat: https://app.example.com/{way_back}\n")
    assert ("/start/" in sent.body) is carried


def test_a_second_round_sends_its_own_and_a_remade_ad_sends_nothing() -> None:
    shipped()
    session = chat(owner())
    [first] = picked(session, 0)
    finished(first, 10)
    assert len(run(10.5)) == 1

    finished(first, 30)  # The ad made again after a fix.
    assert run(30.5) == []

    second, third = picked(session, 40, count=2)
    finished(second, 60)
    finished(third, 61)
    [sent] = run(61.5)
    assert sent.subject == "Your 2 video ads are ready"


@pytest.mark.parametrize(
    "who",
    [
        None,
        {"is_staff": True},
        {"is_active": False},
        {"email": ""},
    ],
)
def test_no_email_for_no_owner_staff_inactive_or_no_address(who: dict[str, Any] | None) -> None:
    shipped()
    user = None
    if who is not None:
        email = str(who.get("email", "shop@example.com"))
        user = User.objects.create_user(
            username="shop", email=email, **{k: v for k, v in who.items() if k != "email"}
        )
    [ad] = picked(chat(user), 0)
    finished(ad, 10)

    assert run(11) == []
    assert Mailed.objects.filter(kind="ads_ready", sent=False).count() == 1


def test_no_email_for_the_machine_key() -> None:
    shipped()
    [ad] = picked(chat(owner(MACHINE_USERNAME)), 0)
    finished(ad, 10)

    assert run(11) == []


def test_an_owner_on_the_app_gets_no_email_now_or_later() -> None:
    shipped()
    user = owner()
    [ad] = picked(chat(user), 0)
    visit = on_the_app(user, 9, 10.5)
    finished(ad, 10)

    assert run(11) == []
    Visit.objects.filter(pk=visit.pk).update(ended_at=at(11.5), last_seen_at=at(11.5))
    assert run(12) == []


def test_a_visit_not_seen_for_90_seconds_is_not_on_the_app() -> None:
    shipped()
    user = owner()
    [ad] = picked(chat(user), 0)
    on_the_app(user, 1, 5)  # The tab was closed without saying so.
    finished(ad, 10)

    assert len(run(11)) == 1


def test_with_recording_off_the_email_goes(settings: Settings) -> None:
    shipped()
    settings.ACTIVITY_RECORDING = False
    user = owner()
    [ad] = picked(chat(user), 0)
    on_the_app(user, 9, 10.5)
    finished(ad, 10)

    assert len(run(11)) == 1


def test_the_first_run_and_a_late_find_mark_and_never_mail() -> None:
    session = chat(owner())
    [ad] = picked(session, 0)
    finished(ad, 10)
    assert run(11) == []  # The first run after the deploy.
    assert run(12) == []

    later = chat(owner("other@example.com"))
    [late] = picked(later, 0)
    finished(late, 20)
    assert run(80.5) == []  # The worker was down for an hour.
    assert run(81) == []
    assert Mailed.objects.filter(kind="ads_ready", sent=True).count() == 0


def test_the_product_name_is_left_out_when_unknown_or_mixed() -> None:
    shipped()
    session = chat(owner(), name="")
    [ad] = picked(session, 0)
    finished(ad, 10)
    [sent] = run(11)
    assert sent.body.startswith("Your video ad is ready.\n")

    mixed = chat(owner("other@example.com"))
    first, second = picked(mixed, 20, count=2)
    other = Product.objects.create(product_url="https://shop.example.com/cup", product_name="Cup")
    Job.objects.filter(pk=second.pk).update(product=other)
    finished(first, 30)
    finished(second, 31)
    [sent] = run(32)
    assert sent.body.startswith("Your 2 video ads are ready.\n")


@pytest.mark.parametrize("off", [{"READY_EMAILS": False}, {"PUBLIC_APP_URL": ""}])
def test_switched_off_sends_nothing_and_leaves_nothing_for_later(
    settings: Settings, off: dict[str, object]
) -> None:
    shipped()
    for name, value in off.items():
        setattr(settings, name, value)
    [ad] = picked(chat(owner()), 0)
    finished(ad, 10)

    assert run(11) == []
    settings.READY_EMAILS = True
    settings.PUBLIC_APP_URL = "https://app.example.com"
    assert run(12) == []


def test_a_failed_send_is_recorded_and_not_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    shipped()
    session = chat(owner())
    [ad] = picked(session, 0)
    finished(ad, 10)

    def refuse(*args: object, **kwargs: object) -> None:
        raise ConnectionError("mail server down")

    monkeypatch.setattr("accounts.emails.send_mail", refuse)
    assert run(11) == []
    assert [warning["kind"] for warning in notices.warnings_for(session)] == ["ready_email_failed"]
    monkeypatch.undo()
    assert run(12) == []


def test_the_wait_names_the_address_while_an_email_will_go(settings: Settings) -> None:
    user = owner()
    session = chat(user)
    [ad] = picked(session, 0)
    on_the_app(user, 0, 0)  # Watching now changes nothing: it is only read at the end.

    wait = ads_wait(session)
    assert wait is not None
    assert wait["email"] == "shop@example.com"

    finished(ad, 10)
    assert ads_wait(session) is None


@pytest.mark.parametrize(
    "change",
    [
        {"is_staff": True},
        {"is_active": False},
        {"email": ""},
        {"username": MACHINE_USERNAME},
        {"READY_EMAILS": False},
        {"PUBLIC_APP_URL": ""},
    ],
)
def test_the_wait_names_no_address_when_no_email_will_go(
    settings: Settings, change: dict[str, object]
) -> None:
    user = owner()
    for name, value in change.items():
        if name.isupper():
            setattr(settings, name, value)
        else:
            setattr(user, name, value)
    user.save()
    session = chat(user)
    picked(session, 0)

    wait = ads_wait(session)
    assert wait is not None
    assert "email" not in wait


def test_a_chat_with_no_owner_names_no_address() -> None:
    session = chat(None)
    picked(session, 0)

    wait = ads_wait(session)
    assert wait is not None
    assert "email" not in wait


def test_an_old_unfinished_ad_keeps_the_round_open_and_the_wait_names_no_address() -> None:
    shipped()
    session = chat(owner())
    picked(session, 0)  # Never finished: nobody went on with it.
    [newer] = picked(session, 30)

    wait = ads_wait(session)
    assert wait is not None
    assert wait["ads"] == 2
    assert "email" not in wait
    finished(newer, 40)
    assert run(41) == []


def test_a_finished_video_older_than_a_day_or_not_yet_made_is_not_looked_at() -> None:
    shipped()
    session = chat(owner())
    [ad] = picked(session, 0)
    finished(ad, 10)

    assert run(9) == []  # Made after the task's moment.
    assert run(10 + 24 * 60 + 1) == []  # Past the day the task looks back.
    assert not Mailed.objects.filter(kind="ads_ready").exists()


def test_the_email_counts_against_the_day_and_skips_the_per_address_limit() -> None:
    cache.clear()
    day = f"accounts:mailed-on:{timezone.now():%Y-%m-%d}"
    for _ in range(emails.DAILY_LIMIT_PER_ADDRESS + 1):
        emails.send_ads_ready("shop@example.com", subject="s", text="t", html="h")

    assert len(mail.outbox) == emails.DAILY_LIMIT_PER_ADDRESS + 1
    assert cache.get(day) == emails.DAILY_LIMIT_PER_ADDRESS + 1
    assert cache.get(f"{day}:shop@example.com") is None


def emailed(session: Session) -> tuple[int, dict[str, str]]:
    """What the chat's address gives someone signed out."""
    answer = APIClient().post(f"/api/sessions/{session.pk}/emailed-video/")
    return answer.status_code, answer.json()


def test_an_older_emails_chat_address_opens_the_video_for_a_shop_with_no_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shipped()
    session = chat(owner())
    dropped, ad, older = picked(session, 0, count=3)
    finished(older, 9)
    finished(ad, 10)
    finished(dropped, 10.5)
    run(11)
    Mailed.objects.update(at=START)
    Job.objects.filter(pk=dropped.pk).update(dropped_at=at(12))

    status, body = emailed(session)
    assert status == 200
    assert body == {"code": watch(ad).rpartition("/")[2]}
    # Watch only, with no way to the app, which has no password for this shop (ticket #2115).
    monkeypatch.setattr(founding_offer, "is_on", lambda: True)
    page = APIClient().get(f"/api/shared/{body['code']}/", {"at": "chat"}).json()
    assert page["download"] == {"state": "none"}


@pytest.mark.parametrize(
    "why", ["password", "staff", "closed", "hidden", "not emailed", "new email", "stopped"]
)
def test_a_chats_address_opens_no_video_otherwise(why: str) -> None:
    shipped()
    user = owner()
    session = chat(user)
    [ad] = picked(session, 0)
    if why == "not emailed":
        on_the_app(user, 9, 10.5)
    finished(ad, 10)
    run(11)
    Mailed.objects.update(at=START if why != "new email" else datetime(2026, 12, 25, tzinfo=UTC))
    if why == "stopped":
        SharedVideo.objects.update(stopped_at=at(12))
    if why == "password":
        user.set_password("pearls-forever")
    user.is_staff = why == "staff"
    user.is_active = why != "closed"
    user.save()
    if why == "hidden":
        Session.objects.filter(pk=session.pk).update(deleted_at=at(12))

    assert emailed(session)[0] == 404
