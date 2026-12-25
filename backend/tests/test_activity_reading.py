"""Reading what shop owners did (spec #1766 "Read API", ticket #1768): everyone's twelve
steps, one person's timeline and the links, made from rows in the database and read by
calling the functions or the endpoints directly."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts.models import (
    Card,
    CardPage,
    Invite,
    MoreAdsAsk,
    PendingSignUp,
    SignUp,
    SignUpLink,
    TermsVersion,
)
from activity import timeline
from activity.models import Row, SharedAnswer, StaffViewer, Visit
from agents.models import ToolCall
from chat import messages
from chat.models import Attachment, MarkedFix, MarkedVideo, Message, Session, SharedVideo
from jobs.models import (
    AgentFix,
    Job,
    OwnerQuestion,
    PlanCard,
    ProducedItem,
    Product,
    Scene,
    SceneStep,
)

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db

# Recording began here; the tests' own rows sit around it.
RECORDED_FROM = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def recording_began() -> None:
    MigrationRecorder.Migration.objects.filter(app="activity", name="0001_initial").update(
        applied=RECORDED_FROM
    )


def at(minutes: float) -> datetime:
    """`minutes` after recording began (negative: before)."""
    return RECORDED_FROM + timedelta(minutes=minutes)


def shop(email: str = "shop@example.com", joined: float = 1) -> User:
    return User.objects.create_user(username=email, email=email, date_joined=at(joined))


def staff() -> User:
    return User.objects.create_user(username="staff@example.com", is_staff=True)


def chat(owner: User, opened: float, name: str = "Double Knot Ring") -> Session:
    made = Session.objects.create(owner=owner, name=name)
    Session.objects.filter(pk=made.pk).update(created_at=at(opened))
    made.refresh_from_db()
    return made


def dated(message: Message, minutes: float) -> Message:
    Message.objects.filter(pk=message.pk).update(created_at=at(minutes))
    message.refresh_from_db()
    return message


def said(
    session: Session, minutes: float, text: str = "https://shop.example.com/ring", **kw: Any
) -> Message:
    return dated(messages.add(session, role=Message.Role.USER, text=text, **kw), minutes)


def ideas_card(session: Session, shown: float, answered: float | None = None) -> PlanCard:
    card = PlanCard.objects.create(session=session, card={"questions": []})
    PlanCard.objects.filter(pk=card.pk).update(
        created_at=at(shown), answered_at=at(answered) if answered is not None else None
    )
    card.refresh_from_db()
    return card


def ad(session: Session, number: int = 1, picked: float | None = None) -> Job:
    product, _ = Product.objects.get_or_create(
        session=session, defaults={"product_url": "https://shop.example.com/ring"}
    )
    return Job.objects.create(
        session=session,
        number=number,
        product=product,
        picked_at=at(picked) if picked is not None else None,
    )


def finished(session: Session, shown: float, number: int = 1, picked: float | None = None) -> str:
    """Ad `number` of the chat finished and shown at `shown`; its file."""
    job = ad(session, number, picked)
    file = f"ads/{session.pk}/ad{number}.mp4"
    ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.FINISHED_AD, file=file)
    dated(
        messages.add(
            session,
            role=Message.Role.AGENT,
            text="Here is your ad.",
            carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, file)],
        ),
        shown,
    )
    return file


def visit(
    user: User, start: float, end: float | None, *, device: str = "phone", **kw: Any
) -> Visit:
    return Visit.objects.create(
        user=user,
        page=f"page-{start}",
        started_at=at(start),
        last_seen_at=at(end if end is not None else start),
        ended_at=at(end) if end is not None else None,
        device=device,
        browser="Safari",
        **kw,
    )


def row(user: User | None, kind: Row.Kind, minutes: float, **kw: Any) -> Row:
    return Row.objects.create(user=user, kind=kind, at=at(minutes), **kw)


def played_ad(user: User, minutes: float, number: int = 1, **details: Any) -> Row:
    return row(
        user,
        Row.Kind.PLAY,
        minutes,
        play=f"play-{minutes}",
        details={"what": "finished_ad", "ad": number, "furthest": 12.4, "length": 19.0} | details,
    )


def steps_of(user: User) -> dict[str, timeline.Step]:
    (person,) = timeline.people([user])
    return {step.key: step for step in person.steps}


# --- Steps -------------------------------------------------------------------------------


def test_each_step_takes_its_first_time() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 2)
    said(ring, 3)
    said(ring, 30)
    ideas_card(ring, 5, answered=6)
    ideas_card(ring, 40, answered=41)
    finished(ring, 20, number=1)
    finished(ring, 50, number=2)
    played_ad(owner, 22)
    played_ad(owner, 23)
    row(owner, Row.Kind.DOWNLOAD, 24, details={"what": "finished_ad", "ad": 1})
    visit(owner, 1, 25)
    visit(owner, 90, 95)
    row(owner, Row.Kind.OFFER_SEEN, 92, details={"where": "stop"})
    row(owner, Row.Kind.OFFER_SEEN, 93, details={"where": "meter"})
    page = card_page(owner, ring, 94)
    card_page(owner, ring, 96)
    card = Card.objects.create(
        user=owner,
        page=page,
        stripe_customer_id="cus_1",
        saved_at=at(94.5),
        terms_version=page.terms_version,
        price=20,
        ads_a_month=30,
        paid_at=at(97),
    )
    assert card.pk

    steps = steps_of(owner)

    assert list(steps) == [
        "signed_up",
        "first_message",
        "ideas_shown",
        "idea_picked",
        "ad_finished",
        "watched",
        "took_it",
        "came_back",
        "offer_seen",
        "card_tapped",
        "card_saved",
        "paid",
    ]
    assert {key: step.at for key, step in steps.items()} == {
        "signed_up": at(1),
        "first_message": at(3),
        "ideas_shown": at(5),
        "idea_picked": at(6),
        "ad_finished": at(20),
        "watched": at(22),
        "took_it": at(24),
        "came_back": at(90),
        "offer_seen": at(92),
        "card_tapped": at(94),
        "card_saved": at(94.5),
        "paid": at(97),
    }
    assert steps["took_it"].label == "Downloaded or shared"
    assert steps["first_message"].took_seconds == 120
    assert steps["came_back"].took_seconds == 66 * 60


def card_page(owner: User, session: Session, opened: float) -> CardPage:
    terms, _ = TermsVersion.objects.get_or_create(number=1, defaults={"text": "Terms."})
    return CardPage.objects.create(
        stripe_id=f"cs_{opened}",
        kind=CardPage.CARD,
        user=owner,
        session=session,
        stripe_customer_id="cus_1",
        terms_version=terms,
        price=20,
        ads_a_month=30,
        opened_at=at(opened),
    )


def test_a_shared_link_the_shop_made_counts_as_taking_the_ad_but_one_staff_made_does_not() -> None:
    owner = shop()
    ring = chat(owner, 2)
    finished(ring, 20)
    shown = Attachment.objects.get(kind=Attachment.Kind.VIDEO)
    SharedVideo.objects.create(attachment=shown, made_by=staff(), made_at=at(25))
    assert steps_of(owner)["took_it"].at is None

    SharedVideo.objects.filter(stopped_at__isnull=True).update(stopped_at=at(26))
    SharedVideo.objects.create(attachment=shown, made_by=owner, made_at=at(30))
    assert steps_of(owner)["took_it"].at == at(30)


def test_took_seconds_skips_steps_not_reached() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 2)
    said(ring, 3)
    finished(ring, 20)

    steps = steps_of(owner)

    assert steps["ideas_shown"].took_seconds is None
    assert steps["ad_finished"].took_seconds == 17 * 60
    assert steps["watched"].took_seconds is None


def test_took_seconds_is_null_when_it_would_be_negative() -> None:
    owner = shop(joined=10)
    said(chat(owner, 2), 3)  # A message dated before the account: a copied chat.

    assert steps_of(owner)["first_message"].took_seconds is None


def test_stopped_at_is_the_last_step_reached() -> None:
    owner = shop()
    ring = chat(owner, 2)
    said(ring, 3)
    ideas_card(ring, 5, answered=6)
    finished(ring, 20)
    row(owner, Row.Kind.OFFER_SEEN, 22, details={"where": "meter"})

    (person,) = timeline.people([owner])

    assert person.stopped_at == "offer_seen"
    assert timeline.people([shop("new@example.com")])[0].stopped_at == "signed_up"


def test_steps_that_need_new_records_are_unknown_only_when_their_start_is_before_recording() -> (
    None
):
    old = shop("old@example.com", joined=-600)
    finished(chat(old, -590), -500)
    old_steps = steps_of(old)
    assert {key for key, step in old_steps.items() if not step.known} == {
        "watched",
        "took_it",
        "came_back",
        "offer_seen",
    }

    played_ad(old, 5)
    assert steps_of(old)["watched"].known

    new = shop("new@example.com", joined=5)
    finished(chat(new, 6), 20)
    assert all(step.known for step in steps_of(new).values())

    # Joined before recording, but no ad finished: only the offer may have been missed.
    joined_only = shop("joined@example.com", joined=-600)
    assert {key for key, step in steps_of(joined_only).items() if not step.known} == {"offer_seen"}


def test_came_back_from_messages_alone_needs_30_minutes_after_the_ad_and_the_last_action() -> None:
    owner = shop(joined=-600)
    ring = chat(owner, -599)
    said(ring, -598)
    finished(ring, -580)
    said(ring, -575)  # Still there five minutes after the ad.
    said(ring, -550)  # 30 min after the ad, but only 25 after the last message.
    said(ring, -500)  # 50 min after the last message: came back.
    said(ring, -400)

    assert steps_of(owner)["came_back"].at == at(-500)


def test_signing_in_to_come_back_is_still_a_return() -> None:
    owner = shop()
    ring = chat(owner, 2)
    finished(ring, 20)
    visit(owner, 2, 25)
    row(owner, Row.Kind.SIGNED_OUT, 25)
    row(owner, Row.Kind.SIGNED_IN, 99.9)
    visit(owner, 100, 110)

    assert steps_of(owner)["came_back"].at == at(100)


def test_a_message_during_a_visit_is_not_a_return() -> None:
    owner = shop()
    ring = chat(owner, 2)
    said(ring, 3)
    finished(ring, 20)
    visit(owner, 2, 120)  # One long visit, still on the page.
    said(ring, 100)

    assert steps_of(owner)["came_back"].at is None
    visit(owner, 160, 170)
    assert steps_of(owner)["came_back"].at == at(160)


# --- Everyone ----------------------------------------------------------------------------


def test_everyone_lists_shops_live_ones_first_then_newest_seen() -> None:
    now = timezone.now()
    staff()
    quiet = shop("quiet@example.com")
    seen_lately = shop("lately@example.com")
    live = shop("live@example.com")
    Visit.objects.create(
        user=seen_lately,
        page="a",
        started_at=at(10),
        last_seen_at=at(20),
        ended_at=at(20),
        device="computer",
        browser="Chrome",
    )
    Visit.objects.create(
        user=live,
        page="b",
        started_at=now - timedelta(minutes=5),
        last_seen_at=now,
        device="phone",
        browser="Safari",
    )

    listed = timeline.everyone()

    assert listed["recorded_from"] == RECORDED_FROM
    assert [person["email"] for person in listed["people"]] == [
        "live@example.com",
        "lately@example.com",
        "quiet@example.com",
    ]
    first = listed["people"][0]
    assert (first["on_now"], first["device"], first["visits"]) == (True, "phone", 1)
    assert listed["people"][1]["on_now"] is False
    assert listed["people"][2]["last_seen_at"] is None
    assert quiet.pk in {person["id"] for person in listed["people"]}


def test_a_visit_with_no_call_for_90_seconds_is_not_on_now() -> None:
    owner = shop()
    stale = timezone.now() - timedelta(seconds=91)
    Visit.objects.create(
        user=owner, page="a", started_at=stale, last_seen_at=stale, device="phone", browser="Safari"
    )

    assert timeline.people([owner])[0].on_now is False


def test_a_person_says_how_they_joined_and_counts_their_chats_visits_days_and_ads() -> None:
    shared = SignUpLink.objects.create()
    one_person = SignUpLink.objects.create(one_use=True)
    by_link = shop("link@example.com")
    SignUp.objects.create(user=by_link, link=shared)
    by_one = shop("one@example.com")
    SignUp.objects.create(user=by_one, link=one_person)
    shop("invited@example.com")
    Invite.objects.create(email="invited@example.com", used_at=at(1))
    ring = chat(by_link, 2)
    chat(by_link, 3).delete()
    chat(by_link, 4)
    said(ring, 5)
    said(ring, 60 * 24 + 5)
    finished(ring, 20, number=1)
    second = finished(ring, 40, number=2)
    shown_again = messages.add(
        ring,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, second)],
    )
    dated(shown_again, 45)
    visit(by_link, 4, 10)
    visit(by_link, 60 * 24, 60 * 24 + 6)

    found = {person.user.username: person for person in timeline.people()}

    assert found["link@example.com"].joined_by == "shared link"
    assert found["one@example.com"].joined_by == "one-person link"
    assert found["invited@example.com"].joined_by == "invite"
    link = found["link@example.com"].as_json()
    assert (link["chats"], link["visits"], link["days"], link["ads_finished"]) == (2, 2, 2, 2)
    assert link["last_seen_at"] == at(60 * 24 + 6)


def test_not_confirmed_sign_ups_are_listed_newest_first() -> None:
    link = SignUpLink.objects.create()
    PendingSignUp.objects.create(email="first@example.com", password="x", link=link, made_at=at(1))
    PendingSignUp.objects.create(email="second@example.com", password="x", link=link, made_at=at(2))

    assert timeline.everyone()["not_confirmed"] == [
        {"email": "second@example.com", "at": at(2)},
        {"email": "first@example.com", "at": at(1)},
    ]


def busy_shop(email: str) -> None:
    owner = shop(email)
    ring = chat(owner, 2)
    said(ring, 3)
    ideas_card(ring, 5, answered=6)
    finished(ring, 20)
    played_ad(owner, 22 + len(email))
    visit(owner, 1, 25)
    row(owner, Row.Kind.OFFER_SEEN, 30, details={"where": "stop"})
    card_page(owner, ring, 40 + len(email))


def test_the_list_makes_no_query_per_person() -> None:
    busy_shop("a@example.com")
    with CaptureQueriesContext(connection) as one:
        timeline.everyone()
    for name in ["bb", "ccc", "dddd", "eeeee"]:
        busy_shop(f"{name}@example.com")
    with CaptureQueriesContext(connection) as five:
        listed = timeline.everyone()

    assert len(listed["people"]) == 5
    assert len(five) == len(one)
    # Three of these read the shops' own links, with and without an account, and the shops with
    # no link that answered a follow-up by letter.
    assert len(one) <= 19


# --- One person's timeline ---------------------------------------------------------------


def owner_question(session: Session, asked: float, answered: float) -> None:
    job = Job.with_dropped.get(session=session, number=1)
    scene = Scene.objects.create(job=job, number=3, line="It ties in one knot.")
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="fixing_agent",
        tool="ask_owner",
        call_id="ask-1",
        arguments={},
    )
    step = SceneStep.objects.create(scene=scene, kind="clip", line=scene.line, tool_call=call)
    question = OwnerQuestion.objects.create(
        scene=scene,
        agent_fix=AgentFix.objects.create(step=step, door="1"),
        tool_call=call,
        question="Have you a video of the ring on a hand?",
        wants=OwnerQuestion.Wants.VIDEO,
    )
    OwnerQuestion.objects.filter(pk=question.pk).update(
        asked_at=at(asked), answered_at=at(answered), answer={"words": "No, only photos."}
    )


# Ad 1 shows 12 min 4 s after it was picked at minute 5.
SHOWN = 17 + 4 / 60


def a_shop_that_did_everything() -> User:
    owner = shop(joined=1)
    SignUp.objects.create(user=owner, link=SignUpLink.objects.create())
    ring = chat(owner, 2)
    gone = chat(owner, 2.5, name="Old chat")
    Session.objects.filter(pk=gone.pk).update(deleted_at=at(2.7))
    said(ring, 3, "https://shop.example.com/ring")
    pasted = said(ring, 3.5, "Ring page words", pasted_page=True)
    card = ideas_card(ring, 4, answered=5)
    said(ring, 5, "Ad 1: “Sisters with matching knot rings”", answers_plan_card=card.pk)
    job = ad(ring, 1, picked=5)
    file = f"ads/{ring.pk}/ad1.mp4"
    ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.FINISHED_AD, file=file)
    shown = dated(
        messages.add(
            ring,
            role=Message.Role.AGENT,
            carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, file)],
        ),
        SHOWN,
    )
    Attachment.objects.filter(message=shown).update(ad=1)
    dropped = ad(ring, 2, picked=6)
    Job.with_dropped.filter(pk=dropped.pk).update(dropped_at=at(7), dropped_words="Not this one.")
    dated(
        messages.add(
            ring, role=Message.Role.NOTICE, level=Message.Level.PROBLEM, text="A clip failed."
        ),
        8,
    )
    fixes = said(ring, 18, "Two fixes")
    marked = MarkedVideo.objects.create(
        message=fixes,
        video_file=file,
        label="Ad 1",
        finished_ad=True,
        ad=1,
        length=19.0,
        newest=True,
        newest_label="Ad 1",
    )
    MarkedFix.objects.create(video=marked, number=1, at=2.0, words="Brighter")
    MarkedFix.objects.create(video=marked, number=2, at=5.0, words="Slower")
    late = said(ring, 19, "Send it now")
    Message.objects.filter(pk=late.pk).update(sent_now_at=at(19.5))
    owner_question(ring, 9, 10)
    link = SharedVideo.objects.create(
        attachment=Attachment.objects.get(message=shown), made_by=owner, made_at=at(20)
    )
    SharedVideo.objects.filter(pk=link.pk).update(stopped_at=at(21))
    page = card_page(owner, ring, 22)
    Card.objects.create(
        user=owner,
        page=page,
        stripe_customer_id="cus_1",
        saved_at=at(23),
        terms_version=page.terms_version,
        price=20,
        ads_a_month=30,
        paid_at=at(24),
        failed_at=at(25),
        failed_reason="Your card was declined.",
        removed_at=at(26),
    )
    MoreAdsAsk.objects.create(user=owner, session=ring, asked_at=at(27), answered_at=at(28))
    assert pasted.pk
    return owner


def by_kind(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    for one in rows:
        found.setdefault(one["kind"], []).append(one)
    return found


def test_every_saved_kind_appears_once_with_its_time_by_and_label() -> None:
    owner = a_shop_that_did_everything()

    rows = by_kind(timeline.person_timeline(owner)["rows"])

    expected = {
        "signed_up": (1, "owner", "Made their account through the shared sign-up link"),
        "chat_hidden": (2.7, "owner", "Deleted the chat"),
        "page_pasted": (3.5, "owner", "Pasted their product page"),
        "ideas_shown": (4, "app", "Showed the Ideas card"),
        "idea_picked": (5, "owner", "Picked an idea on the Ideas card"),
        "ad_dropped": (7, "owner", "Dropped ad 2"),
        "problem_shown": (8, "app", "Showed a problem"),
        "question_asked": (9, "app", "The agent asked about scene 3 of ad 1"),
        "question_answered": (10, "owner", "Answered the question about scene 3 of ad 1"),
        "ad_finished": (SHOWN, "app", "Showed finished ad 1, 12 min 4 s after it was picked"),
        "fixes_sent": (18, "owner", "Sent 2 fixes on Ad 1"),
        "sent_now": (19.5, "owner", "Pressed Send now"),
        "link_made": (20, "owner", "Made a shared link for ad 1"),
        "link_stopped": (21, "owner", "Stopped the shared link for ad 1"),
        "card_tapped": (
            22,
            "owner",
            "Tapped the offer's button (Stripe page opened to save a card)",
        ),
        "card_saved": (23, "owner", "Saved a card"),
        "paid": (24, "app", "Was charged $20"),
        "charge_failed": (25, "app", "The charge failed"),
        "card_removed": (26, "staff", "Staff removed the card"),
        "more_ads_asked": (27, "owner", "Asked for more ads"),
        "ads_added": (28, "staff", "Staff added ads"),
    }
    for kind, (minutes, by, label) in expected.items():
        (one,) = rows[kind]
        assert (one["at"], one["by"], one["label"]) == (at(minutes), by, label), kind
    assert [one["at"] for one in rows["chat_opened"]] == [at(2), at(2.5)]
    assert [one["at"] for one in rows["ad_picked"]] == [at(5), at(6)]
    assert rows["ad_picked"][0]["label"] == "Ad 1 started being made"
    assert [one["label"] for one in rows["message"]] == ["Sent a message", "Sent a message"]
    assert rows["message"][0]["text"] == "https://shop.example.com/ring"
    assert rows["idea_picked"][0]["text"] == "Ad 1: “Sisters with matching knot rings”"
    assert rows["ad_dropped"][0]["text"] == "Not this one."
    assert rows["problem_shown"][0]["text"] == "A clip failed."
    assert rows["charge_failed"][0]["text"] == "Your card was declined."
    assert rows["question_answered"][0]["text"] == "No, only photos."


def test_a_hidden_chats_rows_still_show_and_say_it_is_hidden() -> None:
    owner = shop()
    gone = chat(owner, 2, name="Old chat")
    said(gone, 3, "Hello")
    Session.objects.filter(pk=gone.pk).update(deleted_at=at(4))

    rows = by_kind(timeline.person_timeline(owner)["rows"])

    assert rows["message"][0]["session"] == {"id": str(gone.pk), "name": "Old chat", "hidden": True}
    assert rows["chat_hidden"][0]["at"] == at(4)


def test_recorded_rows_read_as_plain_sentences() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 2)
    visit(owner, 3, 15 + 4 / 60, device="phone", replay="https://us.posthog.com/replay/1")
    row(owner, Row.Kind.SIGNED_IN, 3.1)
    row(owner, Row.Kind.CHAT_SHOWN, 3.2, session=ring)
    row(
        owner,
        Row.Kind.CLICK,
        4,
        details={"name": "Download", "role": "link", "area": "Your ads panel", "control": True},
    )
    row(
        owner,
        Row.Kind.CLICK,
        5,
        details={"name": "Sisters", "role": "", "area": "Chat", "control": False},
    )
    row(owner, Row.Kind.TYPING, 6, details={"name": "Message", "area": "Message box"})
    row(
        owner,
        Row.Kind.FAILED_CALL,
        7,
        details={
            "method": "POST",
            "path": f"/api/sessions/{ring.pk}/messages/",
            "status": 409,
            "said": "Wait for the ad.",
        },
    )
    played_ad(owner, 8)
    played_ad(owner, 8.5, what="own_video", ad=None, furthest=3.0, length=10.0)
    row(owner, Row.Kind.DOWNLOAD, 9, details={"what": "finished_ad", "ad": 1, "name": "Download"})
    row(owner, Row.Kind.OFFER_SEEN, 10, details={"where": "stop"})
    row(owner, Row.Kind.OFFER_SEEN, 11, details={"where": "download"})

    rows = by_kind(timeline.person_timeline(owner)["rows"])

    labels = {kind: [one["label"] for one in found] for kind, found in rows.items()}
    assert labels["visit_started"] == ["Opened the app on a phone in Safari"]
    assert rows["visit_started"][0]["details"]["replay"] == "https://us.posthog.com/replay/1"
    assert labels["visit_ended"] == ["Left the app after 12 min 4 s"]
    assert labels["signed_in"] == ["Signed in"]
    assert labels["chat_shown"] == ["Opened the chat"]
    assert rows["chat_shown"][0]["session"]["id"] == str(ring.pk)
    assert labels["click"] == [
        "Pressed “Download” in Your ads panel",
        "Tapped “Sisters” in Chat (not a button)",
    ]
    assert rows["click"][0]["text"] == "Download"
    assert labels["typing"] == ["Started typing in “Message” in Message box"]
    assert labels["failed_call"] == [
        "The app answered 409 to sending a message: “Wait for the ad.”"
    ]
    assert labels["play"] == [
        "Played finished ad 1 to 0:12 of 0:19",
        "Played their own video to 0:03 of 0:10",
    ]
    assert labels["download"] == ["Downloaded finished ad 1"]
    assert labels["offer_seen"] == [
        "Saw the founding offer in the out-of-ads stop",
        "Saw the founding offer after pressing Download",
    ]


def test_a_shared_links_opens_plays_and_downloads_show_on_the_owners_timeline_by_a_visitor() -> (
    None
):
    owner = shop()
    ring = chat(owner, 2)
    finished(ring, 20)
    shown = Attachment.objects.get(kind=Attachment.Kind.VIDEO)
    Attachment.objects.filter(pk=shown.pk).update(ad=1)
    link = SharedVideo.objects.create(attachment=shown, made_by=staff(), made_at=at(21))
    row(
        None,
        Row.Kind.SHARED_OPENED,
        30,
        session=ring,
        shared_video=link,
        details={"device": "phone", "browser": "Safari"},
    )
    row(
        None,
        Row.Kind.SHARED_PLAY,
        31,
        session=ring,
        shared_video=link,
        play="p1",
        details={"furthest": 19.0, "length": 19.0, "ended": True},
    )
    row(None, Row.Kind.SHARED_DOWNLOAD, 32, session=ring, shared_video=link, details={})

    rows = by_kind(timeline.person_timeline(owner)["rows"])

    assert rows["link_made"][0]["by"] == "staff"
    assert rows["link_made"][0]["label"] == "Staff made a shared link for ad 1"
    assert [(one["by"], one["label"]) for kind in _SHARED for one in rows[kind]] == [
        ("visitor", "Someone opened the shared link to ad 1 on a phone in Safari"),
        ("visitor", "Someone played the shared ad 1 to 0:19 of 0:19"),
        ("visitor", "Someone downloaded the shared ad 1"),
    ]


_SHARED = ["shared_opened", "shared_play", "shared_download"]


def test_rows_are_oldest_first_and_before_and_limit_page_them() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 2)
    for minute in range(3, 9):
        said(ring, minute, f"Message {minute}")

    everything = timeline.person_timeline(owner)
    page = timeline.person_timeline(owner, before=at(7), limit=2)
    first = timeline.person_timeline(owner, before=at(3), limit=2)

    times = [one["at"] for one in everything["rows"]]
    assert times == sorted(times) and everything["more"] is False
    assert [one["text"] for one in page["rows"]] == ["Message 5", "Message 6"]
    assert page["more"] is True
    assert [one["kind"] for one in first["rows"]] == ["signed_up", "chat_opened"]
    assert first["more"] is False
    assert first["rows"][0]["gap"] is None
    assert page["rows"][0]["gap"]["seconds"] == 60


def test_on_page_seconds_is_the_visit_time_inside_a_gap_and_null_before_recording() -> None:
    owner = shop(joined=-10)
    ring = chat(owner, -5)
    visit(owner, 8, 40)
    visit(owner, 12, 14)  # A second tab at the same time adds nothing.
    said(ring, 10)
    said(ring, 20)
    said(ring, 50)

    rows = timeline.person_timeline(owner)["rows"]
    sent = [one for one in rows if one["kind"] == "message"]
    opened = next(one for one in rows if one["kind"] == "chat_opened")

    assert sent[1]["gap"] == {"seconds": 6 * 60, "on_page_seconds": 6 * 60}  # From 14.
    assert sent[2]["gap"] == {"seconds": 10 * 60, "on_page_seconds": 0}  # From the end at 40.
    assert opened["gap"] == {"seconds": 5 * 60, "on_page_seconds": None}


# --- Endpoints ---------------------------------------------------------------------------


def test_a_shop_account_is_refused_all_three_endpoints() -> None:
    owner = shop()
    client = signed_in_client(owner)

    for address in ["/api/activity/", f"/api/activity/{owner.pk}/", "/api/activity/links/"]:
        assert client.get(address).status_code == 403, address


def test_the_machine_key_reads_all_three(settings: Settings) -> None:
    settings.ADFORGE_MACHINE_KEY = "the-right-key"
    owner = shop()
    said(chat(owner, 2), 3, "Hello")
    script = APIClient(HTTP_AUTHORIZATION="Bearer the-right-key")

    listed = script.get("/api/activity/")
    one = script.get(f"/api/activity/{owner.pk}/?limit=2&before=2026-12-10T12:02:30Z")
    linked = script.get("/api/activity/links/")

    assert listed.status_code == 200
    assert [person["email"] for person in listed.json()["people"]] == ["shop@example.com"]
    assert listed.json()["recorded_from"] == "2026-12-10T12:00:00Z"
    assert one.status_code == 200
    assert [row["kind"] for row in one.json()["rows"]] == ["signed_up", "chat_opened"]
    assert one.json()["person"]["id"] == owner.pk
    assert linked.status_code == 200
    assert set(linked.json()) == {"sign_up_links", "shared_videos"}


def test_a_staff_account_or_an_unknown_id_has_no_timeline() -> None:
    julian = staff()
    client = signed_in_client(julian)

    assert client.get(f"/api/activity/{julian.pk}/").status_code == 404
    assert client.get("/api/activity/999999/").status_code == 404


def test_a_bad_before_is_refused() -> None:
    owner = shop()
    client = signed_in_client(staff())

    assert client.get(f"/api/activity/{owner.pk}/?before=soon").status_code == 400
    assert client.get(f"/api/activity/{owner.pk}/?limit=many").status_code == 400


# --- Links -------------------------------------------------------------------------------


def test_links_list_sign_up_links_and_invites_with_their_opens() -> None:
    shared = SignUpLink.objects.create(made_at=at(1))
    SignUpLink.objects.create(one_use=True, made_at=at(2), turned_off_at=at(3))
    invite = Invite.objects.create(email="invited@example.com", made_at=at(4), used_at=at(5))
    SignUp.objects.create(user=shop("a@example.com"), link=shared)
    SignUp.objects.create(user=shop("b@example.com"), link=shared)
    row(
        None,
        Row.Kind.LINK_OPENED,
        6,
        sign_up_link=shared,
        details={"device": "phone", "browser": "Safari"},
    )
    row(
        None,
        Row.Kind.LINK_OPENED,
        7,
        sign_up_link=shared,
        details={"device": "computer", "browser": "Chrome"},
    )
    row(
        None,
        Row.Kind.LINK_OPENED,
        8,
        invite=invite,
        details={"device": "phone", "browser": "Safari"},
    )

    found = timeline.links("https://app.example.com", now=at(10))["sign_up_links"]

    assert [(one["kind"], one["email"], one["working"]) for one in found] == [
        ("invite", "invited@example.com", False),
        ("one-person link", None, False),
        ("shared link", None, True),
    ]
    link = found[2]
    assert (link["opens"], link["last_opened_at"], link["accounts_made"]) == (2, at(7), 2)
    assert link["opened"] == [
        {"at": at(7), "device": "computer", "browser": "Chrome"},
        {"at": at(6), "device": "phone", "browser": "Safari"},
    ]
    assert (found[0]["opens"], found[0]["accounts_made"]) == (1, 1)
    assert found[1]["accounts_made"] == 0


def test_links_list_shared_videos_newest_opened_first_with_plays_and_downloads() -> None:
    owner = shop()
    ring = chat(owner, 2, name="Ring")
    finished(ring, 20, number=1)
    finished(ring, 21, number=2)
    first, second = Attachment.objects.filter(kind=Attachment.Kind.VIDEO).order_by("message__seq")
    Attachment.objects.filter(pk=first.pk).update(ad=1)
    Attachment.objects.filter(pk=second.pk).update(ad=2)
    julian = staff()
    never_opened = SharedVideo.objects.create(attachment=first, made_by=julian, made_at=at(30))
    watched = SharedVideo.objects.create(attachment=second, made_by=owner, made_at=at(22))
    row(
        None,
        Row.Kind.SHARED_OPENED,
        40,
        shared_video=watched,
        session=ring,
        details={"device": "phone", "browser": "Safari"},
    )
    row(
        None,
        Row.Kind.SHARED_PLAY,
        41,
        shared_video=watched,
        session=ring,
        play="x",
        details={"furthest": 12.5, "length": 19.0},
    )
    row(
        None,
        Row.Kind.SHARED_PLAY,
        42,
        shared_video=watched,
        session=ring,
        play="y",
        details={"furthest": 19.0, "length": 19.0},
    )
    row(None, Row.Kind.SHARED_DOWNLOAD, 43, shared_video=watched, session=ring, details={})
    gone = chat(owner, 3)
    finished(gone, 5)
    SharedVideo.objects.create(
        attachment=Attachment.objects.get(message__session=gone), made_by=owner
    )
    Session.objects.filter(pk=gone.pk).update(deleted_at=at(6))

    videos = timeline.links("https://app.example.com/")["shared_videos"]

    assert [one["video"] for one in videos] == ["Ad 2", "Ad 1"]
    top = videos[0]
    assert top["session"] == {"id": str(ring.pk), "name": "Ring"}
    assert (top["owner_email"], top["made_by_email"]) == ("shop@example.com", "shop@example.com")
    assert top["link"] == f"https://app.example.com/watch/{watched.token}"
    assert (top["opens"], top["plays"], top["furthest"], top["length"], top["downloads"]) == (
        1,
        2,
        19.0,
        19.0,
        1,
    )
    assert top["last_opened_at"] == at(40)
    assert [one["kind"] for one in top["seen"]] == [
        "shared_download",
        "shared_play",
        "shared_play",
        "shared_opened",
    ]
    assert videos[1]["made_by_email"] == "staff@example.com"
    assert videos[1]["opens"] == 0 and never_opened.pk


def test_links_count_people_number_them_per_chat_and_word_what_happened() -> None:
    """Spec #1971: People per link, Person N by each viewer's first row on any of the chat's
    links, a press with a play in its page load read as the play, and the words."""
    owner = shop()
    ring = chat(owner, 2, name="Ring")
    finished(ring, 20, number=1)
    finished(ring, 21, number=2)
    first, second = Attachment.objects.filter(kind=Attachment.Kind.VIDEO).order_by("message__seq")
    Attachment.objects.filter(pk=first.pk).update(ad=1)
    Attachment.objects.filter(pk=second.pk).update(ad=2)
    one = SharedVideo.objects.create(attachment=first, made_by=owner, made_at=at(22))
    two = SharedVideo.objects.create(attachment=second, made_by=owner, made_at=at(22))
    phone = {"device": "phone", "browser": "Safari"}
    shared = {"session": ring, "details": phone}
    row(None, Row.Kind.SHARED_OPENED, 30, shared_video=two, viewer="b", page="p0", **shared)
    row(None, Row.Kind.SHARED_OPENED, 31, shared_video=one, viewer="a", page="p1", **shared)
    row(None, Row.Kind.SHARED_OPENED, 32, shared_video=one, viewer="b", page="p2", **shared)
    row(None, Row.Kind.SHARED_PRESSED, 33, shared_video=one, viewer="b", page="p2", **shared)
    row(
        None,
        Row.Kind.SHARED_PLAY,
        34,
        shared_video=one,
        viewer="b",
        page="p2",
        play="b-1",
        session=ring,
        details=phone | {"furthest": 22.0, "length": 22.0, "ended": True},
    )
    row(None, Row.Kind.SHARED_PRESSED, 35, shared_video=one, viewer="a", page="p1", **shared)
    row(None, Row.Kind.SHARED_FAILED, 36, shared_video=one, page="p9", **shared)

    videos = {video["video"]: video for video in timeline.links("https://a.test/")["shared_videos"]}

    ad1 = videos["Ad 1"]
    assert (ad1["opens"], ad1["people"], ad1["plays"]) == (2, 2, 1)
    assert [(seen["person"], seen["what"], seen["device"]) for seen in ad1["seen"]] == [
        (None, "the video wouldn't load", "phone"),
        ("Person 2", "pressed play, but it never started", "phone"),
        ("Person 1", "played to 0:22 of 0:22", "phone"),
        ("Person 1", "opened", "phone"),
        ("Person 2", "opened", "phone"),
    ]
    assert videos["Ad 2"]["people"] == 1
    assert videos["Ad 2"]["seen"][0]["person"] == "Person 1"
    labels = [
        one["label"]
        for one in timeline.person_timeline(owner)["rows"]
        if one["kind"] in ("shared_pressed", "shared_failed", "shared_play")
    ]
    assert labels == [
        "Person 1 played the shared ad 1 to 0:22 of 0:22",
        "Person 2 pressed play on the shared ad 1, but it never started",
        "The shared ad 1 wouldn't load for someone",
    ]


def test_a_link_that_asks_says_how_far_each_viewer_got() -> None:
    """Opened, watched to the end, saw the question, answered. Not known for a viewer from
    before "saw" was recorded; an answer means it was seen; staff's own are left out."""
    MigrationRecorder.Migration.objects.filter(app="activity", name="0010_shared_asked").update(
        applied=at(40)
    )
    julian = staff()
    ring = chat(julian, 2)
    finished(ring, 20)
    Attachment.objects.update(ad=1)
    link = SharedVideo.objects.create(attachment=Attachment.objects.get(), made_by=julian)
    StaffViewer.objects.create(viewer="julian")
    to_the_end = {"furthest": 15.0, "length": 15.0, "ended": True}
    for viewer, start in (("early", 30), ("saw", 50), ("skipped", 60), ("julian", 70)):
        shared: dict[str, Any] = {"shared_video": link, "session": ring, "viewer": viewer}
        row(None, Row.Kind.SHARED_OPENED, start, **shared)
        if viewer != "skipped":
            row(None, Row.Kind.SHARED_PLAY, start + 1, play=viewer, details=to_the_end, **shared)
        if viewer in ("saw", "julian"):
            row(None, Row.Kind.SHARED_ASKED, start + 2, **shared)
        if viewer == "early":  # Back since: they may have seen it the first time.
            row(None, Row.Kind.SHARED_OPENED, 55, **shared)

    def reached() -> tuple[int, list[tuple[str, str]]]:
        (video,) = timeline.links("https://a.test/")["shared_videos"]
        return video["saw_question"], [
            (one["person"], "".join("x" if s["at"] else "-?"[not s["known"]] for s in one["steps"]))
            for one in video["people_steps"]
        ]

    assert reached() == (1, [("Person 1", "xx?-"), ("Person 2", "xxx-"), ("Person 3", "x---")])
    SharedAnswer.objects.create(shared_video=link, viewer="early", answer="yes")
    assert reached() == (2, [("Person 1", "xxxx"), ("Person 2", "xxx-"), ("Person 3", "x---")])

    (video,) = timeline.links("https://a.test/")["shared_videos"]
    assert "saw the question" in [one["what"] for one in video["seen"]]

    # A shop's own link asks nothing.
    Session.objects.update(owner=shop())
    (video,) = timeline.links("https://a.test/")["shared_videos"]
    assert (video["saw_question"], video["people_steps"]) == (None, [])
    assert "Person 2 saw the question under the shared ad 1" in [
        one["label"]
        for one in timeline.person_timeline(User.objects.get(username="shop@example.com"))["rows"]
    ]


def test_a_link_made_before_recording_began_says_so() -> None:
    owner = shop()
    ring = chat(owner, -30)
    finished(ring, -20)
    old = SharedVideo.objects.create(
        attachment=Attachment.objects.get(kind=Attachment.Kind.VIDEO),
        made_by=owner,
        made_at=at(-10),
    )

    found = timeline.links("https://a.test/")["shared_videos"]

    assert found[0]["not_recorded_before"] == "Dec 10, 4:00 AM PT"
    assert old.pk
