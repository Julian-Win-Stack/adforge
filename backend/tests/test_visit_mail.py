"""Emails to staff about each real visit of a shop (activity/visit_mail.py): it comes, it stays, it
left. Direct calls of the minute task. What a real visit is has its own tests
(test_activity_story.py)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.utils import timezone
from pytest_django import Settings

from activity import in_the_app, story, tasks, timeline, visit_mail
from activity.models import Mailed, OwnAccount, Row, Visit
from chat import messages
from chat.models import Message, Session

from .test_activity_in_the_app import AD, on, sent

pytestmark = pytest.mark.django_db

# Dec 30 2026, 5:39 PM Pacific.
START = datetime(2026, 12, 31, 1, 39, tzinfo=UTC)
type Run = Callable[[float], list[mail.EmailMessage]]


def at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


@pytest.fixture
def julian(settings: Settings) -> User:
    cache.clear()
    settings.PUBLIC_APP_URL = "https://app.example.com"
    settings.ACTIVITY_ALERTS = True
    return User.objects.create_user("julian@example.com", "julian@example.com", is_staff=True)


@pytest.fixture
def run(julian: User, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Run:
    """Runs the minute task at that minute; the emails it sent. The first run is behind it."""

    def once(minutes: float) -> list[mail.EmailMessage]:
        before = len(mail.outbox)
        monkeypatch.setattr(timezone, "now", lambda: at(minutes))
        tasks.mail_staff_about_shops(now=at(minutes))
        assert "Couldn't mail staff" not in caplog.text
        return list(mail.outbox[before:])

    assert once(-60 * 24 * 30) == []
    return once


def shop(name: str = "scrubs", joined: float = -60 * 24 * 8) -> User:
    """An account that signed up, with the email about that behind it."""
    email = f"hi@{name}.example"
    user = User.objects.create_user(email, email, date_joined=at(joined))
    Mailed.objects.create(user=user, kind="signed_up", at=at(joined))
    return user


def stays(user: User, start: float, end: float, *, gone: bool = False, **more: Any) -> Visit:
    """The app on the shop's screen from one minute to the other; `gone`: it left it then."""
    given = {"page": f"p{start}", "device": "computer", "browser": "Chrome"} | more
    return Visit.objects.create(
        user=user,
        started_at=at(start),
        last_seen_at=at(end),
        ended_at=at(end) if gone else None,
        **given,
    )


def on_until(visit: Visit, end: float, *, gone: bool = False) -> None:
    Visit.objects.filter(pk=visit.pk).update(
        last_seen_at=at(end), ended_at=at(end) if gone else None
    )


def did(user: User, minutes: float, kind: str = "play", *, page: str = "", **details: Any) -> Row:
    return Row.objects.create(
        user=user, kind=kind, at=at(minutes), page=page, details=details or AD
    )


def subjects(sent: list[mail.EmailMessage]) -> list[str]:
    return [str(one.subject) for one in sent]


def lines(sent: list[mail.EmailMessage]) -> list[str]:
    [one] = sent
    return str(one.body).strip().split("\n\n")


CLIP: dict[str, Any] = {"what": "clip", "ad": 1, "length": 5.0, "furthest": 5.0, "started": True}


def test_a_visit_is_followed_from_when_it_comes_to_when_it_left(run: Run, julian: User) -> None:
    scrubs = shop()
    link = sent(scrubs, julian)
    stays(scrubs, -60 * 24 * 8, -60 * 24 * 8 + 5, gone=True)
    Mailed.objects.create(user=scrubs, kind="visit_left", key=at(-60 * 24 * 8).isoformat())
    on(link, at(-300), "shared_play", furthest=16.0, length=16.0)
    on(link, at(-5), "shared_play", furthest=16.0, length=16.0)
    on(link, at(-4), "shared_locked")
    hidden = on(link, at(-3), "shared_download")
    Row.objects.filter(pk=hidden.pk).update(hidden_at=at(-2))

    visit = stays(scrubs, 0, 0.2)
    assert run(0.3) == []  # Only a look so far.
    did(scrubs, 0.4)
    on_until(visit, 1)
    came = run(1)
    assert subjects(came) == ["Scrubs is in the app now"]
    page = f"https://app.example.com/activity/{scrubs.pk}"
    assert lines(came) == [
        "Scrubs (hi@scrubs.example) came into the app at 5:39 PM, on a computer. "
        "This is its first real visit since it signed up: Dec 22, 8 days ago.",
        "Just before, on the video you emailed:",
        "5:34 PM · Watched Ad 1 to the end, pressed Download and was asked for a card",
        "In the app so far:",
        "5:39 PM · Came to the app",
        "5:39 PM · Played finished ad 1 to the end",
        "Where it stands: no ad made · got as far as watching its ad · no card.",
        f"See it live: {page}",
    ]

    did(scrubs, 2, **CLIP, scene=1)
    did(scrubs, 3, **CLIP, scene=2)
    on_until(visit, 4, gone=True)
    assert run(5) == []  # Not within 5 minutes of the last one.
    news = run(6)
    assert subjects(news) == ["Scrubs, still in the app: played 2 scene clips"]
    assert lines(news) == [
        "New since 5:40 PM:",
        "5:41 PM · Played scene 1's clip of ad 1 to the end",
        "5:42 PM · Played scene 2's clip of ad 1 to the end",
        "Right now: away from the tab since 5:43 PM.",
        f"See it live: {page}",
    ]
    assert run(12) == []  # Nothing new.

    left = run(14)
    assert subjects(left) == ["Scrubs left after 4 min: played 2 scene clips, played finished ad 1"]
    assert lines(left)[:4] == [
        "Scrubs left at 5:43 PM. In the app 4 min, on its screen 4 min.",
        "The whole visit: played 2 scene clips, played finished ad 1.",
        "Before it, on the video you emailed:",
        "5:34 PM · Watched Ad 1 to the end, pressed Download and was asked for a card",
    ]
    assert run(15) == run(60) == []


def test_the_visit_an_account_is_made_in_starts_with_the_sign_up_email(run: Run) -> None:
    new = User.objects.create_user("new@example.com", "new@example.com", date_joined=at(0))
    visit = stays(new, 0, 1)
    did(new, 0.5)
    assert subjects(run(1)) == ["New shop signed up: new@example.com"]
    on_until(visit, 5)
    assert run(5) == []
    news = run(6)
    assert subjects(news) == ["new@example.com, still in the app: played finished ad 1"]
    assert lines(news)[0] == "New since 5:39 PM:"


def test_quick_looks_staffs_looks_and_staffs_accounts_mail_nothing(run: Run) -> None:
    stays(shop("quick"), 0, 0.2, gone=True)
    stays(shop("seen"), 0, 5, by_staff=True)
    own = shop("own")
    OwnAccount.objects.create(user=own)
    stays(own, 0, 5)
    for name in ("helper@example.com", "machine"):
        stays(User.objects.create_user(name, name, is_staff=name != "machine"), 0, 5)
    assert run(5) == run(20) == []


def test_a_visit_found_late_is_told_only_once_it_is_over(run: Run) -> None:
    late, old = shop("late"), shop("old")
    visit = stays(late, -70, 0)
    stays(old, -60 * 24 * 2, -60 * 24 - 1, gone=True)
    assert run(1) == run(7) == []
    on_until(visit, 7, gone=True)
    [left] = subjects(run(18))
    assert left.startswith("hi@late.example left after 1 h 17 min: ")


def test_a_visit_over_while_nothing_ran_is_still_told(run: Run) -> None:
    assert run(0) == []
    stays(shop("away"), 5, 10, gone=True)
    assert subjects(run(120)) == ["hi@away.example left after 5 min: only looked"]


@pytest.mark.parametrize("why", ["first run", "alerts off"])
def test_visits_already_there_are_only_marked(run: Run, settings: Settings, why: str) -> None:
    if why == "first run":
        Mailed.objects.filter(kind="visit_first_run").delete()
    else:
        settings.ACTIVITY_ALERTS = False
    over, still = shop("over"), shop("still")
    stays(over, -60, -30, gone=True)
    visit = stays(still, -5, 0)
    assert run(0) == []
    settings.ACTIVITY_ALERTS = True
    did(still, 6)
    on_until(visit, 7, gone=True)
    assert run(7) == run(18) == []
    stays(over, 30, 31)
    assert subjects(run(31)) == ["hi@over.example is in the app now"]


def coming(run: Run, **more: Any) -> tuple[User, Visit]:
    """A shop whose first email just went, at minute 1."""
    user = shop()
    visit = stays(user, 0, 1, **more)
    did(user, 0.5)
    assert len(run(1)) == 1
    return user, visit


def test_a_look_of_staffs_beside_it_is_no_part_of_the_visit(run: Run) -> None:
    user = shop()
    stays(user, -80, -3, page="a", by_staff=True)
    visit = stays(user, 0, 1)
    came = run(1)
    assert "came into the app at 5:39 PM" in lines(came)[0]
    on_until(visit, 3, gone=True)
    stays(user, 4, 20, page="b", by_staff=True)
    did(user, 5, page="b")
    assert run(7) == []
    assert lines(run(13))[:2] == [
        "hi@scrubs.example left at 5:42 PM. In the app 3 min, on its screen 3 min.",
        "The whole visit: only looked.",
    ]
    assert run(31) == []


@pytest.mark.parametrize("what", ["away", "problem", "staff wrote", "chat named", "closed"])
def test_what_is_no_news_sends_nothing(run: Run, julian: User, what: str) -> None:
    user, visit = coming(run)
    chat = Session.objects.create(owner=user)
    Session.objects.filter(pk=chat.pk).update(created_at=at(1.5))
    on_until(visit, 7)
    [told] = [lines(run(7))]
    assert told[1] == "5:40 PM · Started the chat"
    if what == "away":
        on_until(visit, 8, gone=True)
        stays(user, 11, 13, page="p0")
    elif what == "problem":
        did(user, 8, "failed_call", what="GET /api/sessions/", status=500)
    elif what == "staff wrote":
        wrote = messages.add(chat, role=Message.Role.USER, text="Hi", sent_by=julian)
        Message.objects.filter(pk=wrote.pk).update(created_at=at(8))
    elif what == "chat named":
        Session.objects.filter(pk=chat.pk).update(name="Red Mug")
    else:
        did(user, 8)
        Visit.objects.filter(pk=visit.pk).update(
            last_seen_at=at(9), ended_at=at(9), ended_how=Visit.EndedHow.CLOSED
        )
    if what != "closed":
        Visit.objects.filter(user=user, ended_at=None).update(last_seen_at=at(13))
    assert run(13) == []


def test_a_visit_just_before_midnight_is_no_day_ago(run: Run) -> None:
    user = shop()
    stays(user, 361, 363, gone=True)  # 11:40 PM.
    assert len(run(362)) == 1
    assert len(run(374)) == 1
    stays(user, 384, 385)
    assert "Its last real visit was 23 min before, on Dec 30 at 11:40 PM." in lines(run(385))[0]


def test_a_visit_the_morning_before_is_a_day_ago(run: Run) -> None:
    user = shop()
    stays(user, -500, -498, gone=True)  # 9:19 AM.
    run(-499)
    run(-480)
    stays(user, 384, 385)
    assert "Its last real visit was Dec 30, 1 day ago." in lines(run(385))[0]


def answered(chat: Session, minutes: float, text: str) -> None:
    answer = messages.add(chat, role=Message.Role.AGENT, text=text)
    Message.objects.filter(pk=answer.pk).update(created_at=at(minutes))


def test_what_was_done_while_it_was_away_is_told_when_it_comes_again(run: Run) -> None:
    user, visit = coming(run)
    chat = Session.objects.create(owner=user)
    Session.objects.filter(pk=chat.pk).update(created_at=at(0.6))
    on_until(visit, 2, gone=True)
    answered(chat, 5, "Told at once.")
    assert "Told at once." in str(run(6)[0].body)
    answered(chat, 7, "Your ad is being made.")
    assert run(11.5) == []
    assert "left after 2 min" in subjects(run(13))[0]
    stays(user, 14, 16, page="again")
    came = lines(run(15))
    told = came.index("While it was away:")
    assert came[told + 1 : told + 3] == [
        "5:46 PM · Agent answered: “Your ad is being made.”",
        "In the app so far:",
    ]


def test_without_visits_kept_nobody_is_known_to_be_away(run: Run) -> None:
    user = shop()
    chat = Session.objects.create(owner=user)
    Session.objects.filter(pk=chat.pk).update(created_at=at(0.1))
    did(user, 0.1)
    assert len(run(1)) == 1
    answered(chat, 5, "Here are three ideas.")
    assert subjects(run(6.5)) == ["hi@scrubs.example, still in the app: the agent answered"]


@pytest.mark.parametrize(
    ("whose", "told"),
    [
        (["agent", "shop"], "pressed “New chat”"),
        (["agent", "app"], "the agent answered"),
        (["app"], "showed the Ideas card"),
    ],
)
def test_the_subject_names_the_shop_first_and_quotes_no_agent(whose: list[str], told: str) -> None:
    what = {"agent": "Agent answered", "shop": "Pressed “New chat”", "app": "Showed the Ideas card"}
    new = [story.Thing(who, START, what[who], "", True, who, what[who]) for who in whose]
    time = story.Time(None, [], set())  # type: ignore[arg-type]
    visit = visit_mail._Visit(None, None, time, None, [], None, START)  # type: ignore[arg-type]
    assert visit._in_a_few_words(new) == told


def test_a_look_away_from_before_the_last_email_is_not_new_since_it(run: Run) -> None:
    user, visit = coming(run)
    on_until(visit, 2, gone=True)
    did(user, 1.5, **CLIP, scene=1)
    assert "still in the app" in subjects(run(6))[0]
    stays(user, 7, 12, page="p0")
    did(user, 8, **CLIP, scene=2)
    assert lines(run(11))[:3] == [
        "New since 5:45 PM:",
        "5:47 PM · Played scene 2's clip of ad 1 to the end",
        "Right now: on the page.",
    ]


def test_what_the_agent_does_while_the_shop_is_away_waits_for_it(run: Run) -> None:
    user, visit = coming(run)
    chat = Session.objects.create(owner=user)
    Session.objects.filter(pk=chat.pk).update(created_at=at(0.6))
    on_until(visit, 2, gone=True)
    run(6)
    answered(chat, 7, "I'm checking the picture.")
    assert run(11.5) == []
    stays(user, 11.6, 14, page="p0")
    back = run(12)
    assert subjects(back) == ["hi@scrubs.example, still in the app: the agent answered"]
    assert "5:46 PM · Agent answered: “I'm checking the picture.”" in lines(back)


def test_coming_back_alone_is_no_news(run: Run) -> None:
    user, visit = coming(run)
    on_until(visit, 2, gone=True)
    did(user, 7, "link_opened", page="again")
    stays(user, 7, 9, page="again")
    assert run(8) == []


def test_without_the_cache_only_what_is_new_since_the_last_email_is_told(run: Run) -> None:
    user, visit = coming(run)
    did(user, 3, **CLIP, scene=1)
    on_until(visit, 6)
    cache.clear()
    news = lines(run(6))
    assert news[1:3] == [
        "5:42 PM · Played scene 1's clip of ad 1 to the end",
        "Right now: on the page.",
    ]


def test_what_a_shop_does_after_the_email_that_it_left_is_a_new_visit(run: Run) -> None:
    user, visit = coming(run)
    [left] = run(12)
    assert "left after 1 min" in str(left.subject)
    did(user, 9)  # Sent only once its connection was back.
    stays(user, 14, 16, page="again")
    came = run(16)
    assert subjects(came) == ["hi@scrubs.example is in the app now"]
    assert "came into the app at 5:53 PM" in lines(came)[0]
    assert "Its last real visit was earlier that day, at 5:39 PM." in lines(came)[0]
    assert subjects(run(27)) == ["hi@scrubs.example left after 2 min: only looked"]
    assert run(28) == []


def test_the_first_email_warns_of_another_shops_browser_and_the_last_links_the_chat(
    run: Run,
) -> None:
    other = shop("other")
    stays(other, -300, -290, viewer="b1", gone=True)
    Mailed.objects.create(user=other, kind="visit_left", key=at(-300).isoformat())
    user = shop()
    visit = stays(user, 0, 1, viewer="b1")
    came = lines(run(1))
    assert "This browser also used hi@other.example's account (Dec 30, 12:39 PM)" in came
    chat = Session.objects.create(owner=user)
    Session.objects.filter(pk=chat.pk).update(created_at=at(1.5))
    on_until(visit, 2, gone=True)
    assert lines(run(12))[-1] == f"The chat: https://app.example.com/chats/{chat.pk}"


@pytest.mark.parametrize(
    ("reached", "said"),
    [
        ([], "no ad made · no card."),
        (["signed_up"], "no ad made · got as far as signing up · no card."),
        (["watched", "came_back"], "no ad made · got as far as watching its ad · no card."),
        (["card_tapped"], "no ad made · tapped the card button."),
        (["card_tapped", "card_saved"], "no ad made · card saved."),
        (["card_saved", "paid"], "no ad made · paid."),
    ],
)
def test_where_a_shop_stands(julian: User, reached: list[str], said: str) -> None:
    [person] = timeline.people([shop()])
    steps = [timeline.Step(key, label, START, None, True) for key, label in timeline.STEPS]
    person.steps = [one for one in steps if one.key in reached]
    assert in_the_app.where_it_stands(person) == f"Where it stands: {said}"


def test_every_step_can_be_said() -> None:
    keys = {key for key, _ in (*timeline.STEPS, *timeline.SHOP_LINK_STEPS)}
    assert keys == {*in_the_app._GOT_TO, *in_the_app._MONEY, *in_the_app._NOT_HOW_FAR}


def test_at_most_60_a_day(run: Run) -> None:
    for number in range(visit_mail.DAILY_CAP):
        Mailed.objects.create(kind="visit_left", key=f"{number}", at=at(-1))
    stays(shop(), 0, 1)
    assert run(1) == []


def test_one_shop_that_cant_be_read_holds_back_no_other(
    run: Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    broken, fine = shop("broken"), shop("fine")
    for one in (broken, fine):
        stays(one, 0, 1)
    read = visit_mail._send

    def send(user: User, *args: Any, **more: Any) -> None:
        if user == broken:
            raise ValueError
        read(user, *args, **more)

    monkeypatch.setattr(visit_mail, "_send", send)
    visit_mail.send_due(now=at(1))
    assert subjects(mail.outbox) == ["hi@fine.example is in the app now"]
    assert f"account {broken.pk}" in caplog.text
