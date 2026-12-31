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
from activity import answer_mail, reported, timeline
from activity.models import (
    FixPointerEnd,
    Mailed,
    Row,
    ScreenPart,
    SharedAnswer,
    StaffViewer,
    Visit,
)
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
from outreach.models import ShopLink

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


def test_a_card_its_shop_took_off_is_told_apart_from_one_staff_did() -> None:
    owner = a_shop_that_did_everything()
    Card.objects.filter(user=owner).update(removed_by=owner)

    [removed] = by_kind(timeline.person_timeline(owner)["rows"])["card_removed"]

    assert (removed["by"], removed["label"]) == ("owner", "Removed its card")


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


# --- A shop's story: videos, sittings, folded rows (spec #2138, ticket #2142) -------------------


def visits(user: User, page: str, *stretches: tuple[float, float], **kw: Any) -> list[Visit]:
    """One page load on screen for each of these stretches, in minutes."""
    return [
        Visit.objects.create(
            user=user,
            page=page,
            started_at=at(start),
            last_seen_at=at(end),
            ended_at=at(end),
            device="phone",
            browser="Safari",
            **kw,
        )
        for start, end in stretches
    ]


def did(user: User | None, kind: Row.Kind, minutes: float, page: str = "p", **details: Any) -> Row:
    return row(user, kind, minutes, page=page, details=details)


def labels(user: User, **asked: Any) -> list[str]:
    return [one["label"] for one in timeline.person_timeline(user, **asked)["rows"]]


def words_of(kind: Row.Kind, **details: Any) -> str:
    return timeline.row_words(Row(kind=kind, details=details))


SECOND = 1 / 60
CLIP: dict[str, Any] = {"what": "clip", "ad": 1, "scene": 2}
PLAY_BUTTON: dict[str, Any] = {"name": "Play video", "role": "button", "area": "Chat"}


def a_shop_that_watched_the_scenes_and_took_the_ad() -> User:
    """The timeline #2138 starts from, as it was stored before that shipped: three scene clips
    played nine times, the finished ad shown, downloaded 6 s later and never played, and 33
    visits, most of them a look at another tab."""
    owner = shop(joined=1)
    ring = chat(owner, 2)
    said(ring, 3)
    visits(owner, "load-1", *((2 + n * 0.5, 2 + n * 0.5 + 5 * SECOND) for n in range(20)))
    visits(owner, "load-2", *((13 + n * 0.5, 13 + n * 0.5 + 0.4) for n in range(12)))
    visits(owner, "load-3", (90, 90))
    for n in range(9):
        minutes = 13 + n * 0.5
        did(owner, Row.Kind.CLICK, minutes, "load-2", **PLAY_BUTTON)
        details = {"what": "clip", "ad": 1, "scene": n % 3 + 1, "ended": True}
        details |= {"furthest": 5.0, "length": 5.0}
        row(
            owner,
            Row.Kind.PLAY,
            minutes + SECOND,
            session=ring,
            page="load-2",
            play=str(n),
            details=details,
        )
    finished(ring, 18, picked=5)
    took = {"what": "finished_ad", "ad": 1, "name": "Download"}
    row(owner, Row.Kind.DOWNLOAD, 18 + 6 * SECOND, session=ring, page="load-2", details=took)
    return owner


def test_the_story_says_the_ad_was_never_played_and_when_it_was_downloaded() -> None:
    owner = a_shop_that_watched_the_scenes_and_took_the_ad()

    story = timeline.person_timeline(owner)
    stored = timeline.person_timeline(owner, raw=True)["rows"]

    ad_video, *clips = story["videos"]
    assert ad_video["sentence"] == (
        "Finished ad 1: never played in the app · downloaded Dec 10, 4:18 AM, 6 s after it was"
        " shown (what plays after a download can't be seen)"
    )
    assert (ad_video["plays"], ad_video["downloads"]) == (0, [at(18 + 6 * SECOND)])
    assert (ad_video["shown_at"], ad_video["seen_at"]) == (at(18), None)
    assert ad_video["session"]["name"] == "Double Knot Ring"
    assert {one["name"]: (one["plays"], one["to_the_end"]) for one in clips} == {
        "Scene 1's clip of ad 1": (3, 3),
        "Scene 2's clip of ad 1": (3, 3),
        "Scene 3's clip of ad 1": (3, 3),
    }
    assert clips[0]["sentence"] == (
        "Scene 3's clip of ad 1: played 3 times, to the end 3 times, last Dec 10, 4:17 AM"
    )
    # 33 visits were 66 rows; nine presses are part of their plays.
    assert len(stored) == 66 + 9 + 9 + 1 + 6
    assert not any("after 0 s" in one["label"] for one in story["rows"])
    folded = by_kind(story["rows"])
    assert (len(folded["visit_started"]), len(folded.get("visit_ended", []))) == (3, 2)
    assert "click" not in folded and len(story["rows"]) < len(stored) / 2
    # The message at minute 3 and each play part the looks away.
    first, second, *_ = folded["away"]
    assert (first["label"], first["count"]) == (
        "Away from the tab twice, 50 s in all",
        2,
    )
    assert (second["label"], second["count"], len(second["folded"])) == (
        "Away from the tab 17 times, 7 min 5 s in all",
        17,
        34,
    )
    assert folded["visit_ended"][0]["label"] == "Left the app after 1 min 40 s on the page"
    assert [one["number"] for one in story["sittings"]] == [1, 2]
    assert story["sittings"][0]["sentence"] == (
        "Made their account, sent a message, played 3 scene clips (9 times), downloaded finished"
        " ad 1"
    )


def test_a_hidden_and_shown_tab_is_one_row_with_the_link_that_hid_it() -> None:
    owner = shop(joined=1)
    visits(owner, "p", (2, 3), (3 + 13 * SECOND, 4), (4 + 8 * SECOND, 5), ended_how="hidden")
    picture: dict[str, Any] = {"name": "Scene 2", "role": "link", "area": "Chat", "new_tab": True}
    picture |= {"to": "/media/a.png", "what": "picture", "ad": 1, "scene": 2}
    did(owner, Row.Kind.CLICK, 4 - SECOND, **picture)

    rows = timeline.person_timeline(owner)["rows"]

    assert [(one["kind"], one["label"]) for one in rows] == [
        ("signed_up", "Made their account"),
        ("visit_started", "Opened the app on a phone in Safari"),
        ("away", "Away from the tab for 13 s"),
        ("click", "Opened scene 2's picture of ad 1 in a new tab, back after 8 s"),
        ("visit_ended", "Switched away after 2 min 39 s on the page"),
    ]
    assert [len(one["folded"] or []) for one in rows] == [0, 0, 2, 3, 0]
    assert (rows[2]["over_seconds"], rows[3]["over_seconds"]) == (13, 9)
    assert rows[4]["gap"]["seconds"] == 52  # From the return, not from the press.


def test_a_long_time_away_from_a_page_is_a_leave_not_a_tab_switch() -> None:
    owner = shop(joined=1)
    visits(owner, "p", (2, 3), (40, 41), ended_how="hidden")

    assert labels(owner)[1:] == [
        "Opened the app on a phone in Safari",
        "Switched away after 1 min",
        "Opened the app on a phone in Safari",
        "Switched away after 1 min",
    ]


@pytest.mark.parametrize(
    ("how", "active", "ending"),
    [
        ("closed", 5, "Closed or left the page after 1 min"),
        ("hidden", 5, "Switched away after 1 min"),
        ("", 5, "Lost contact after 1 min"),
        ("", 0, "Left the app after 1 min"),  # From before a page said how it ended.
    ],
)
def test_a_visit_says_how_it_ended(how: str, active: float, ending: str) -> None:
    owner = shop(joined=1)
    visits(owner, "p", (2, 3), ended_how=how, active_seconds=active)
    did(owner, Row.Kind.SCROLL, 2.5)

    assert labels(owner)[-1] == ending


def test_signing_out_comes_after_its_press_and_ends_the_visit() -> None:
    owner = shop(joined=1)
    Visit.objects.create(
        user=owner,
        page="p",
        started_at=at(2),
        last_seen_at=at(3),
        device="phone",
        browser="Safari",
        active_seconds=5,
    )
    did(owner, Row.Kind.CLICK, 3 - SECOND / 2, name="Account options", role="button")
    row(owner, Row.Kind.SIGNED_OUT, 3)
    # The press's own call reached the server a moment later.
    did(owner, Row.Kind.CLICK, 3 + SECOND / 4, name="Sign out", role="menuitem")

    assert labels(owner)[-3:] == ["Pressed “Sign out”", "Signed out", "Left the app after 1 min"]


def test_the_same_press_again_and_again_is_one_row_that_holds_them() -> None:
    owner = shop(joined=1)
    press: dict[str, Any] = {
        "name": "Next",
        "role": "button",
        "area": "Ideas card",
        "control": True,
    }
    for n in range(4):
        did(owner, Row.Kind.CLICK, 2 + n * 3 * SECOND, **press, thing=f"Idea {n + 1} of 5")
        did(owner, Row.Kind.SEEN, 2 + n * 3 * SECOND + SECOND, name="Ideas card")
    did(owner, Row.Kind.CLICK, 3, **press | {"name": "Back"})
    did(owner, Row.Kind.CLICK, 3.05, **press)

    presses = by_kind(timeline.person_timeline(owner)["rows"])["click"]

    assert [one["label"] for one in presses] == [
        "Pressed “Next” 4 times in Ideas card, over 9 s",
        "Pressed “Back” in Ideas card",
        "Pressed “Next” in Ideas card",
    ]
    assert (presses[0]["count"], presses[0]["over_seconds"]) == (4, 9)
    assert [one["label"] for one in presses[0]["folded"]][1] == (
        "Pressed “Next” on Idea 2 of 5 in Ideas card"
    )
    assert presses[1]["folded"] is None


def test_quick_taps_on_a_spot_that_is_no_button_are_one_row() -> None:
    owner = shop(joined=1)
    for n in range(4):
        did(owner, Row.Kind.CLICK, 2 + n * 0.5 * SECOND, area="Chat", name="", control=False)
    for n in range(2):
        did(owner, Row.Kind.CLICK, 3 + n * 0.5 * SECOND, area="Chat", name="", control=False)

    assert labels(owner)[1:] == [
        "Tapped the same spot 4 times, nothing there to press",
        "Tapped an empty spot in Chat (not a button)",
        "Tapped an empty spot in Chat (not a button)",
    ]


def test_the_same_failed_call_for_hours_is_one_problem_and_asks_no_more_queries() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 1.5)
    failed: dict[str, Any] = {
        "method": "GET",
        "path": f"/api/sessions/{ring.pk}/",
        "status": 404,
        "said": "",
    }
    did(owner, Row.Kind.FAILED_CALL, 2, **failed)
    with CaptureQueriesContext(connection) as one:
        timeline.person_timeline(owner)
    Row.objects.bulk_create(
        Row(user=owner, kind="failed_call", at=at(2 + n * 0.05), details=failed)
        for n in range(1, 483)
    )
    did(owner, Row.Kind.CLICK, 10, name="Menu", role="button")
    did(owner, Row.Kind.FAILED_CALL, 11, **failed | {"status": 500})

    with CaptureQueriesContext(connection) as many:
        rows = timeline.person_timeline(owner)["rows"]

    assert len(many) == len(one)
    problem, other = by_kind(rows)["failed_call"]
    assert problem["label"] == (
        "The app answered 404 to loading the chat, 483 times over 24 min 6 s"
    )
    assert (problem["count"], problem["over_seconds"]) == (483, 24 * 60 + 6)
    assert (problem["group"], problem["warn"], len(problem["folded"])) == ("problems", True, 483)
    assert other["folded"] is None


def test_a_row_of_a_failed_call_that_grew_adds_its_times() -> None:
    owner = shop(joined=1)
    failed: dict[str, Any] = {"method": "GET", "path": "/api/usage/", "status": 502}
    did(owner, Row.Kind.FAILED_CALL, 2, **failed, times=20, seconds=57)
    did(owner, Row.Kind.FAILED_CALL, 3, **failed, times=5, seconds=12)

    (problem,) = by_kind(timeline.person_timeline(owner)["rows"])["failed_call"]

    assert (problem["count"], problem["over_seconds"]) == (25, 72)


def test_a_press_of_play_is_part_of_the_play_it_began() -> None:
    owner = shop(joined=1)
    did(owner, Row.Kind.CLICK, 2, **PLAY_BUTTON)
    did(owner, Row.Kind.PLAY, 2, **CLIP, area="Chat", started=True, furthest=5.0, length=5.0)
    did(owner, Row.Kind.CLICK, 3, **PLAY_BUTTON)
    did(owner, Row.Kind.CLICK, 3 + 4 * SECOND, **PLAY_BUTTON)
    did(owner, Row.Kind.PLAY, 3, **CLIP, area="Chat", started=False, waited=4.0, stopped="paused")
    did(owner, Row.Kind.CLICK, 4, **PLAY_BUTTON | {"area": "Your ads panel"})
    did(owner, Row.Kind.PLAY, 4, **CLIP, area="Chat", started=True, auto=True)

    rows = timeline.person_timeline(owner)["rows"][1:]

    assert [(one["kind"], one["label"]) for one in rows] == [
        ("play", "Played scene 2's clip of ad 1 to 0:05 of 0:05"),
        (
            "play",
            "Pressed play on scene 2's clip of ad 1, but it never started (waited 4 s), pressed"
            " again while it loaded, which stopped it",
        ),
        ("click", "Pressed “Play video” in Your ads panel"),
        ("play", "Played scene 2's clip of ad 1 to 0:00, started by itself"),
    ]
    assert [len(one["folded"] or []) for one in rows] == [2, 3, 0, 0]
    assert rows[1]["warn"] is True and rows[1]["details"]["started"] is False


def test_a_press_on_the_video_itself_is_part_of_its_play_or_said_alone() -> None:
    owner = shop(joined=1)
    video: dict[str, Any] = {"name": "video", "role": "video", "control": False, "area": "Chat"}
    did(owner, Row.Kind.CLICK, 2, **video)
    did(owner, Row.Kind.PLAY, 2, **CLIP, area="Chat", started=True, furthest=5.0, length=5.0)
    for moment in range(3):
        did(owner, Row.Kind.CLICK, 3 + moment * SECOND, **video, thing="Ad 1")

    assert labels(owner)[1:] == [
        "Played scene 2's clip of ad 1 to 0:05 of 0:05",
        *["Pressed on the video itself on Ad 1 in Chat"] * 3,
    ]


def test_a_play_reads_as_it_really_went() -> None:
    ended = {"started": True, "ended": True, "furthest": 5.0, "length": 5.0, "watched": 5.0}
    clip = {"what": "clip", "ad": 1, "scene": 1}
    assert words_of(Row.Kind.PLAY, **clip, **ended, sound=True, waited=16.2) == (
        "Played scene 1's clip of ad 1 to the end (0:05), watched 5 s, sound on, after waiting"
        " 16 s for it to start"
    )
    never = {"what": "finished_ad", "ad": 1, "started": False, "waited": 7.0, "stopped": "left"}
    assert words_of(Row.Kind.PLAY, **never) == (
        "Pressed play on finished ad 1, but it never started (left after 7 s)"
    )
    busy = {"started": True, "furthest": 12.0, "length": 20.0, "watched": 9.0, "sound": False}
    busy |= {"fullscreen": True, "rate": 1.5, "stalled": 3.0, "pauses": 3, "back": 1}
    assert words_of(Row.Kind.PLAY, what="sound", ad=1, scene=3, stopped="paused", **busy) == (
        "Played scene 3's sound of ad 1 to 0:12 of 0:20, watched 9 s, no sound, full screen,"
        " at 1.5 times the speed, stopped 3 s to load, paused twice, went back once"
    )


NEW_WORDS: list[tuple[Row.Kind, dict[str, Any], str]] = [
    (
        Row.Kind.DOWNLOAD,
        {"what": "finished_ad", "ad": 1, "how": "share_menu"},
        "Downloaded finished ad 1 through the share menu",
    ),
    (
        Row.Kind.DOWNLOAD_STOPPED,
        {"what": "finished_ad", "ad": 1, "why": "closed"},
        "Opened the share menu to save finished ad 1, then closed it without saving",
    ),
    (
        Row.Kind.DOWNLOAD_STOPPED,
        {"what": "finished_ad", "ad": 1, "why": "failed"},
        "Tried to download finished ad 1, but it failed",
    ),
    (
        Row.Kind.MENU_OPENED,
        {"on": "video", "what": "finished_ad", "ad": 1, "blocked": True, "area": "Chat"},
        "Right-clicked or held finished ad 1 in Chat, where the app keeps the save menu off",
    ),
    (
        Row.Kind.CLICK,
        {"name": "Terms", "role": "link", "to": "/terms", "new_tab": True, "area": "Menu"},
        "Pressed “Terms” in Menu, which leads to /terms in a new tab",
    ),
    (
        Row.Kind.CLICK,
        {"name": "Sound", "role": "switch", "state": "on", "off": False},
        "Pressed “Sound”, now on",
    ),
    (
        Row.Kind.CLICK,
        {"name": "Send", "role": "button", "off": True},
        "Pressed “Send”, which was switched off",
    ),
    (
        Row.Kind.CLICK,
        {"name": "", "role": "link", "area": "Chat"},
        "Pressed a link with no name in Chat",
    ),
    (Row.Kind.CLICK, {"name": "", "role": "button"}, "Pressed a button with no name"),
    (
        Row.Kind.PICKED,
        {"name": "Language", "choice": "Spanish", "area": "Chat", "thing": "Ad 2"},
        "Picked “Spanish” for “Language” on Ad 2 in Chat",
    ),
    (Row.Kind.KEY, {"key": "Escape", "area": "Offer box"}, "Pressed the Escape key in Offer box"),
    (
        Row.Kind.TYPING,
        {"name": "Message", "area": "Chat", "seconds": 12, "chars": 43, "pasted": True},
        "Typed in “Message” in Chat for 12 s, 43 characters in it, pasted some of it",
    ),
    (
        Row.Kind.TYPING,
        {"name": "Password", "area": "", "seconds": 4, "chars": None, "pasted": False},
        "Typed in “Password” for 4 s",
    ),
    (
        Row.Kind.FILES_PICKED,
        {"how": "drop", "count": 3, "pictures": 2, "videos": 1, "others": 0, "bytes": 4_200_000}
        | {"area": "Message box"},
        "Dropped 3 files (2 pictures, 1 video, 4.2 MB) in Message box",
    ),
    (
        Row.Kind.COPIED,
        {"how": "copy", "from": "page", "chars": 43, "area": "Chat"},
        "Copied 43 characters from the page in Chat",
    ),
    (
        Row.Kind.SCROLL,
        {"area": "Chat", "seconds": 6, "up": True, "reached": "top"},
        "Scrolled up in Chat for 6 s, to the top",
    ),
    (
        Row.Kind.SEEN,
        {"name": "finished ad", "thing": "Ad 2", "area": "Your ads panel"},
        "Finished ad (Ad 2) came on their screen in Your ads panel",
    ),
    (
        Row.Kind.SEEN,
        {"name": "Ideas card", "area": "Ideas card"},
        "Ideas card came on their screen",
    ),
    (
        Row.Kind.PAGE_LOADED,
        {"how": "navigate", "path": "/terms", "keys": [], "from": "google.com", "ready_ms": 1240}
        | {"device": "phone", "browser": "Safari"},
        "Loaded the page /terms, from google.com, ready in 1.2 s on a phone in Safari",
    ),
    (Row.Kind.PAGE_LOADED, {"how": "reload", "path": "/"}, "Reloaded the start page"),
    (
        Row.Kind.PAGE_LOADED,
        {"how": "navigate", "path": "/start/…"},
        "Loaded their own link's page",
    ),
    (
        Row.Kind.PAGE_LOADED,
        {"how": "navigate", "path": "/", "keys": ["card"], "from": "checkout.stripe.com"},
        "Came back from Stripe's card page, with a card saved",
    ),
    (
        Row.Kind.PAGE_LOADED,
        {"how": "navigate", "path": "/", "keys": [], "from": "checkout.stripe.com"},
        "Came back from Stripe's card page, without saving a card",
    ),
    (Row.Kind.PAGE_SHOWN, {"path": "/account"}, "Went to the page /account"),
    (
        Row.Kind.APP_ERROR,
        {"message": "x is undefined", "where": "Chat.js:12", "how": "error", "times": 3},
        "The app hit an error: x is undefined (Chat.js:12), 3 times",
    ),
    (
        Row.Kind.SLOW_CALL,
        {"method": "POST", "path": "/api/sessions/", "ms": 7100, "status": 201},
        "The app took 7 s for starting a chat",
    ),
    (
        Row.Kind.FAILED_CALL,
        {"method": "POST", "path": "/api/sessions/x/plan-cards/2/answer/", "status": 500},
        "The app answered 500 to picking an idea",
    ),
    (
        Row.Kind.FAILED_CALL,
        {"method": "POST", "path": "/api/auth/password/", "status": 400},
        "The app answered 400 to setting a password",
    ),
    (Row.Kind.OFFLINE, {"seconds": 70}, "Lost the internet connection for 1 min 10 s"),
    (
        Row.Kind.VIDEO_FAILED,
        {"what": "sound", "ad": 1, "scene": 2, "area": "Chat"},
        "Scene 2's sound of ad 1 wouldn't load in Chat",
    ),
    (
        Row.Kind.SIGN_IN_FAILED,
        {"device": "phone", "browser": "Safari"},
        "Tried to sign in, but it failed on a phone in Safari",
    ),
    (Row.Kind.RESET_ASKED, {}, "Asked to reset their password"),
    (Row.Kind.PASSWORD_SET, {"how": "first"}, "Set their first password"),
    (
        Row.Kind.SHARED_STAY,
        {"seconds": 63, "active_seconds": 20, "scrolled": True},
        "Someone on the page of the shared a video: stayed 1 min 3 s on the page (doing something"
        " for 20 s, scrolled)",
    ),
    (
        Row.Kind.SHARED_CLICK,
        {"name": "Make an ad", "role": "link", "to": "/"},
        "Someone on the page of the shared a video: Pressed “Make an ad”, which leads to /",
    ),
]


@pytest.mark.parametrize(("kind", "details", "label"), NEW_WORDS)
def test_new_rows_read_as_plain_sentences(
    kind: Row.Kind, details: dict[str, Any], label: str
) -> None:
    assert words_of(kind, **details) == label


@pytest.mark.parametrize("kind", list(Row.Kind))
def test_every_kind_has_words_and_none_quotes_nothing(kind: Row.Kind) -> None:
    label = words_of(kind)

    assert "“”" not in label and "None" not in label
    if kind not in (Row.Kind.SIGNED_IN, Row.Kind.SIGNED_OUT):
        assert label != kind.replace("_", " ").capitalize()


def test_a_shared_pages_new_rows_show_in_the_shops_words() -> None:
    assert timeline.shared_words(Row(kind="shared_stay", details={"seconds": 20})) == (
        "stayed 20 s on the page"
    )
    pressed = Row(kind="shared_click", details={"name": "Make an ad", "role": "link"})
    assert timeline.shared_words(pressed) == "pressed “Make an ad”"


def test_sittings_split_after_30_minutes_and_count_what_was_in_them() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 2)
    first = visits(owner, "p", (2, 10), active_seconds=120)[0]
    ScreenPart.objects.create(user=owner, page="p", number=0, data=b"x", size=1)
    said(ring, 5)
    finished(ring, 25)
    visits(owner, "q", (39.5, 41), ended_how="closed")
    did(owner, Row.Kind.OFFER_SEEN, 40, "q", where="stop")
    visits(owner, "r", (71, 72))

    story = timeline.person_timeline(owner)

    one, two = story["sittings"]
    assert (one["start"], one["end"], one["length_seconds"]) == (at(1), at(41), 40 * 60)
    assert (one["on_page_seconds"], one["active_seconds"]) == (9.5 * 60, 120)
    assert (two["number"], two["active_seconds"], two["sentence"]) == (2, None, "Only looked")
    assert one["devices"] == ["phone, Safari"]
    assert one["recordings"] == [{"page": "p", "at": first.started_at}]
    assert one["counts"]["money"] == 1 and set(one["counts"]) == {
        *("videos", "presses", "typing", "looking", "messages"),
        *("app", "money", "problems", "staff", "visitors"),
    }
    assert one["sentence"] == "Made their account, sent a message, saw the offer"
    assert {row["sitting"] for row in story["rows"]} == {1, 2}
    message = by_kind(story["rows"])["message"][0]
    assert message["recording"] == {"page": "p", "at": at(5)}


def test_a_message_with_no_visit_at_that_time_makes_a_note() -> None:
    owner = shop(joined=-10)
    ring = chat(owner, -9)
    said(ring, -8)  # Before recording began: nothing to miss.
    said(ring, 5)
    said(ring, 15)
    visits(owner, "p", (100, 110))
    said(ring, 105)

    assert timeline.person_timeline(owner)["notes"] == [
        "Visits, presses and plays from before recording began, Dec 10, 4:00 AM PT, were never"
        " kept.",
        "Nothing came from their browser between Dec 10, 4:05 AM PT and Dec 10, 4:15 AM PT,"
        " though they used the app then: it may block the app's records.",
    ]


def test_a_visit_from_staffs_browser_is_marked_on_its_rows_and_noted() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 1.5)
    visits(owner, "theirs", (2, 3))
    did(owner, Row.Kind.CHAT_SHOWN, 2.5, "theirs")
    visits(owner, "mine", (60, 70), by_staff=True)
    did(owner, Row.Kind.CHAT_SHOWN, 61, "mine")
    said(ring, 62)
    finished(ring, 63)

    story = timeline.person_timeline(owner)

    assert story["notes"] == [
        "1 visit was probably you: from a browser or network that staff use, last on Dec 10,"
        " 5:00 AM PT."
    ]
    assert [one["by_staff"] for one in story["sittings"]] == [False, True]
    marked = [one["kind"] for one in story["rows"] if one["by_staff"]]
    assert marked == ["visit_started", "chat_shown", "message", "visit_ended"]


def test_words_left_in_the_message_box_say_they_were_not_sent() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 1.5)
    visits(owner, "p", (2, 10), ended_how="closed")
    box: dict[str, Any] = {"name": "Message", "area": "Message box", "seconds": 5, "chars": 20}
    did(owner, Row.Kind.TYPING, 3, **box)
    said(ring, 4)
    did(owner, Row.Kind.TYPING, 8, **box)

    typed = by_kind(timeline.person_timeline(owner)["rows"])["typing"]

    assert [one["label"].endswith("not sent") for one in typed] == [False, True]


def test_a_play_that_never_started_is_not_watched() -> None:
    owner = shop(joined=1)
    finished(chat(owner, 2), 20)
    played_ad(owner, 22, started=False)
    assert steps_of(owner)["watched"].at is None

    played_ad(owner, 23, started=True)
    assert steps_of(owner)["watched"].at == at(23)


def test_the_story_of_a_video_with_every_number() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 2)
    finished(ring, 20)
    ad_one: dict[str, Any] = {"what": "finished_ad", "ad": 1}
    seen: dict[str, Any] = {"name": "finished ad", "thing": "Ad 1", "area": "Your ads panel"}
    row(owner, Row.Kind.SEEN, 20.5, session=ring, details=seen)
    reports: list[dict[str, Any]] = [
        {"started": True, "watched": 9.0, "furthest": 9.0},
        {"started": True, "watched": 15.0, "furthest": 15.0, "ended": True},
        {"started": False},
    ]
    for n, more in enumerate(reports):
        details = ad_one | {"length": 15.0} | more
        row(owner, Row.Kind.PLAY, 21 + n, play=str(n), session=ring, details=details)
    row(owner, Row.Kind.VIDEO_FAILED, 24, session=ring, details=ad_one)
    row(owner, Row.Kind.DOWNLOAD_STOPPED, 25, session=ring, details=ad_one | {"why": "closed"})

    (video,) = timeline.person_timeline(owner)["videos"]

    assert video["seen_at"] == at(20.5)
    assert (video["plays"], video["never_started"], video["failed_loads"]) == (2, 1, 1)
    assert (video["watched_seconds"], video["furthest"], video["length"]) == (24.0, 15.0, 15.0)
    assert (video["first_played_at"], video["last_played_at"]) == (at(21), at(22))
    assert video["warn"] is True
    assert video["sentence"] == (
        "Finished ad 1: played twice, 24 s watched, to the end once, last Dec 10, 4:22 AM ·"
        " first came on their screen Dec 10, 4:20 AM · pressed play once but"
        " it never started · wouldn't load once · started a download once"
        " without finishing it"
    )


def test_what_the_app_already_saves_shows_too() -> None:
    owner = shop(joined=1)
    ring = chat(owner, 2)
    dated(messages.add(ring, role=Message.Role.AGENT, text="Which photo? " * 40), 3)
    Mailed.objects.create(user=owner, kind="ads_ready", key=f"{ring.pk}:1.5", at=at(4))
    Mailed.objects.create(user=owner, kind="ads_ready", key=f"{ring.pk}:2", at=at(5), sent=False)
    FixPointerEnd.objects.create(
        user=owner, job=ad(ring), session=ring, how="closed", ended_at=at(6)
    )

    rows = by_kind(timeline.person_timeline(owner)["rows"])

    (wrote,) = rows["agent_said"]
    assert (wrote["by"], wrote["group"], wrote["main_step"]) == ("app", "app", False)
    assert len(wrote["text"]) == 300
    (mailed,) = rows["ready_email"]
    assert mailed["session"]["id"] == str(ring.pk)
    assert rows["fix_pointer_ended"][0]["label"] == "Closed the pointer at Mark a fix on ad 1"


def test_rows_from_before_sign_in_are_the_accounts_own_when_its_browser_or_link_made_them() -> None:
    owner = shop(joined=10)
    link = ShopLink.objects.create(
        shop_name="Ring shop", email="shop@example.com", account=owner, made_at=at(0.5)
    )
    visits(owner, "p", (11, 12), viewer="their-browser")
    press: dict[str, Any] = {"name": "Make my ad", "role": "button"}
    row(None, Row.Kind.LINK_OPENED, 1, shop_link=link, viewer="phone")
    row(None, Row.Kind.CLICK, 2, shop_link=link, viewer="", details=press)
    row(None, Row.Kind.CLICK, 3, viewer="phone", details=press | {"name": "Terms"})
    row(None, Row.Kind.CLICK, 4, viewer="their-browser", details=press | {"name": "Sign in"})
    row(None, Row.Kind.CLICK, 5, viewer="a-stranger", details=press)

    rows = timeline.person_timeline(owner)["rows"]

    assert [(one["label"], one["group"]) for one in rows][:5] == [
        ("Their own link was made", "staff"),
        ("Opened their own link", "visitors"),
        ("Before signing in: Pressed “Make my ad”", "visitors"),
        ("Before signing in: Pressed “Terms”", "visitors"),
        ("Before signing in: Pressed “Sign in”", "visitors"),
    ]
    assert sum("Before signing in" in one["label"] for one in rows) == 3


def test_raw_gives_each_stored_row_and_text_the_folded_story() -> None:
    owner = a_shop_that_watched_the_scenes_and_took_the_ad()
    client = signed_in_client(staff())

    raw = client.get(f"/api/activity/{owner.pk}/?raw=1").json()
    text = client.get(f"/api/activity/{owner.pk}/?as=text")

    stored = {one["id"] for one in raw["rows"] if one["id"].startswith("row-")}
    assert stored == {f"row-{pk}" for pk in Row.objects.values_list("pk", flat=True)}
    assert len({one["id"] for one in raw["rows"]}) == len(raw["rows"])
    assert all(one["folded"] is None and one["count"] is None for one in raw["rows"])
    folded = timeline.person_timeline(owner)["rows"]
    inside = {one["id"] for row in folded for one in (row["folded"] or [row])}
    assert inside == {one["id"] for one in raw["rows"]}

    assert text["Content-Type"] == "text/plain; charset=utf-8"
    written = text.content.decode()
    assert written.index("Finished ad 1: never played") < written.index("Sitting 1, ")
    assert "Dec 10, 4:18 AM PT  Downloaded finished ad 1\n" in written
    assert "Sent a message: “https://shop.example.com/ring”" in written


def test_an_older_page_of_rows_keeps_the_whole_storys_videos_and_sittings() -> None:
    owner = a_shop_that_watched_the_scenes_and_took_the_ad()

    whole = timeline.person_timeline(owner)
    page = timeline.person_timeline(owner, before=whole["rows"][-3]["at"], limit=5)

    assert page["rows"] == whole["rows"][-8:-3]
    assert (page["videos"], page["sittings"]) == (whole["videos"], whole["sittings"])


def test_an_absurd_number_breaks_no_page() -> None:
    owner = shop(joined=1)
    huge = 1e300
    session = chat(owner, 2)
    link = SharedVideo.objects.create(attachment=finished_attachment(session), made_by=owner)
    kinds = (Row.Kind.TYPING, Row.Kind.SCROLL, Row.Kind.OFFLINE, Row.Kind.FAILED_CALL)
    for kind in kinds:
        did(owner, kind, 3, seconds=huge, times=2)
        did(owner, kind, 4, seconds=huge, times=2)
    did(owner, Row.Kind.PLAY, 5, started=False, waited=huge)
    row(
        None, Row.Kind.SHARED_STAY, 6, session=session, shared_video=link, details={"seconds": huge}
    )

    assert len(labels(owner)) > 5
    assert reported.amount(huge) == reported.MOST


def finished_attachment(session: Session) -> Attachment:
    message = messages.add(session, role=Message.Role.AGENT, text="Your ad")
    return Attachment.objects.create(
        message=message, file="a/ad.mp4", kind=Attachment.Kind.VIDEO, position=1, ad=1
    )


def test_a_shared_play_that_never_started_is_told_once_and_counts_as_none() -> None:
    owner = shop(joined=1)
    session = chat(owner, 2)
    link = SharedVideo.objects.create(attachment=finished_attachment(session), made_by=owner)
    of_link: dict[str, Any] = {"session": session, "shared_video": link, "viewer": "v", "page": "p"}
    row(None, Row.Kind.SHARED_PRESSED, 3, **of_link)
    row(None, Row.Kind.SHARED_PLAY, 3, **of_link, play="x", details={"started": False})

    (video,) = timeline.links("https://x.test")["shared_videos"]

    assert video["plays"] == 0
    assert [one["what"] for one in video["seen"]] == ["pressed play, but it never started"]
    assert answer_mail.watched(Row.objects.all()) == "no play recorded"


def test_a_video_the_browser_kept_from_playing_by_itself_was_not_pressed() -> None:
    owner = shop(joined=1)
    did(owner, Row.Kind.PLAY, 2, **CLIP, auto=True, started=False, waited=4.0)

    story = timeline.person_timeline(owner)

    assert "tried to play by itself" in story["rows"][-1]["label"]
    assert story["videos"] == []
    assert "pressed play" not in story["sittings"][-1]["sentence"]


def test_a_raw_press_keeps_its_exact_time() -> None:
    owner = shop(joined=1)
    row(owner, Row.Kind.SIGNED_OUT, 3)
    pressed = did(owner, Row.Kind.CLICK, 3 + SECOND / 4, name="Sign out")

    rows = timeline.person_timeline(owner, raw=True)["rows"]

    assert rows[-1]["at"] == pressed.at
