"""Staff's In the app tab: every shop with an account, by when it last came, with what it did that
day in the app and on the videos Julian sent it, and how far it got. What counts is a real visit
(story.Time.real) and what was done on a sent video, never a page that only loaded nor staff's own
looks. Every sentence on the page is made here, in Pacific time."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any

from django.core.cache import cache
from django.db.models import Count, Max
from django.utils import timezone

from accounts.models import Card, CardPage, MoreAdsAsk
from chat.models import Message, Session, SharedVideo
from jobs.models import Job, OwnerQuestion

from . import shops, staff_looks, story, timeline
from .models import FixPointerEnd, PostAnswer, Row, Visit
from .shops import Everything, SentVideo, Shop
from .words import count, day_of, duration, moment, short_day, time_of_day, whose

LINES = 4
_KEPT_FOR = timedelta(days=7)
# Who opened a video is not enough: programs that check an email's links open them too.
_DONE_ON_A_VIDEO = {
    Row.Kind.SHARED_PLAY,
    Row.Kind.SHARED_PRESSED,
    Row.Kind.SHARED_DOWNLOAD,
    Row.Kind.SHARED_LOCKED,
    Row.Kind.SHARED_CARD,
}
# Coming back is told by the days it came.
_NOT_HOW_FAR = {"came_back"}
_HOW_FAR = {"watched": "Watched their ad"}
_MONEY = {"card_tapped", "card_saved", "paid"}
# The other steps and the furthest about money, as an email says them.
_GOT_TO = {
    "signed_up": "signing up",
    "link_sent": "getting its own link",
    "link_opened": "opening its own link",
    "started": "starting",
    "first_message": "its first message",
    "ideas_shown": "seeing its ideas",
    "idea_picked": "picking an idea",
    "ad_finished": "having its ad finished",
    "watched": "watching its ad",
    "took_it": "downloading or sharing its ad",
    "offer_seen": "seeing the offer",
}
_CARD = (("paid", "paid"), ("card_saved", "card saved"), ("card_tapped", "tapped the card button"))


@dataclass
class OnAVideo:
    """What one person did on one day with one video staff sent: when it began and was last."""

    at: datetime
    last: datetime
    words: str


@dataclass(frozen=True)
class Look:
    """What a row tells of one time a shop came (story.Time)."""

    start: datetime
    end: datetime
    on_screen: timedelta | None
    sentence: str
    browsers: frozenset[str]
    real: bool

    @classmethod
    def of(cls, time: story.Time) -> Look:
        return cls(
            time.start,
            time.end,
            time.on_screen,
            time.sentence,
            frozenset(time.browsers),
            time.real,
        )


@dataclass
class Came:
    """One shop with an account, and the times it came."""

    shop: Shop
    person: timeline.Person
    # Oldest first, staff's left out.
    looks: list[Look]
    on_videos: list[OnAVideo]
    # The real visit that goes on now, and the newest thing told of it.
    on_now: Look | None = None
    newest_told: tuple[datetime, str] | None = None

    @property
    def real(self) -> list[Look]:
        return [one for one in self.looks if one.real]

    @property
    def newest(self) -> datetime | None:
        """When it last came: its newest real visit, or the newest thing done on a sent video."""
        times = [self.real[-1].start] if self.real else []
        return max([*times, *(one.last for one in self.on_videos)], default=None)

    @property
    def day(self) -> date | None:
        """The day its row tells of."""
        newest = self.on_now.start if self.on_now else self.newest
        return day_of(newest) if newest else None


def everything(*, now: datetime | None = None) -> dict[str, Any]:
    """GET /api/activity/in-the-app/."""
    now = now or timezone.now()
    found = Everything()
    own = staff_looks.own_accounts()
    came = _read({pk: shop for pk, shop in found.account_shop.items() if pk not in own})
    came.sort(key=lambda one: one.newest or one.person.user.date_joined, reverse=True)
    came.sort(key=lambda one: one.on_now is None)
    return {
        "counts": _counts(came, day_of(now)),
        "shops": [_row(one, found, day_of(now)) for one in came],
        "never_started": _never_started(found, day_of(now)),
        "own": [
            {
                "account": person.user.pk,
                "email": timeline.email_of(person.user),
                "last_seen": (
                    _when(person.last_seen_at, day_of(now)) if person.last_seen_at else None
                ),
            }
            for pk, shop in found.account_shop.items()
            if pk in own and (person := shop.person)
        ],
    }


def _read(listed: Mapping[int, Shop]) -> list[Came]:
    """Each account with the times it came. Working those out takes a tenth of a second an
    account, so they are kept until something new is recorded of it."""
    names = _kept_as([shop.person for shop in listed.values() if shop.person])
    kept: dict[str, list[Look]] = cache.get_many(names.values())
    came = []
    for pk, shop in listed.items():
        person = shop.person
        if person is None:
            continue
        videos = on_videos(shop.videos)
        if (looks := kept.get(names[pk])) is not None:
            came.append(Came(shop, person, looks, videos))
            continue
        found = timeline.gathered(person.user, person=person)
        times = story.visits(found)
        one = Came(shop, person, [Look.of(time) for time in times], videos)
        came.append(one)
        if not times or times[-1].live is None:
            cache.set(names[pk], one.looks, _KEPT_FOR.total_seconds())
        elif times[-1].real:
            one.on_now = one.looks[-1]
            told = story.things_told(times[-1], found.chats)
            one.newest_told = (told[-1].at, told[-1].words) if told else None
    return came


def _kept_as(people: list[timeline.Person]) -> dict[int, str]:
    """The name each account's times are kept under: another one once there is a new row, visit or
    message, a visit went on, or this package changed. A shop whose browser blocks the app's records
    leaves no row of what it did, so whatever else tells of it (timeline.gathered) counts too."""
    ids = [one.user.pk for one in people]
    facts: dict[int, list[object]] = {
        one.user.pk: [_code(), one.last_seen_at, *(step.at for step in one.steps)] for one in people
    }
    for counted in (
        Row.objects.filter(user__in=ids)
        .values_list("user")
        .annotate(Count("pk"), Max("pk"), Max("at")),
        Visit.objects.filter(user__in=ids)
        .values_list("user")
        .annotate(Count("pk"), Max("last_seen_at"), Max("ended_at")),
        Message.objects.filter(session__owner__in=ids)
        .values_list("session__owner")
        .annotate(Count("pk"), Max("pk")),
        Session.objects.filter(owner__in=ids)
        .values_list("owner")
        .annotate(Count("pk"), Max("deleted_at")),
        Job.with_dropped.filter(session__owner__in=ids)
        .values_list("session__owner")
        .annotate(Count("pk"), Max("picked_at"), Max("dropped_at")),
        OwnerQuestion.objects.filter(scene__job__session__owner__in=ids)
        .values_list("scene__job__session__owner")
        .annotate(Count("pk"), Max("answered_at")),
        SharedVideo.objects.filter(attachment__message__session__owner__in=ids)
        .values_list("attachment__message__session__owner")
        .annotate(Count("pk"), Max("stopped_at")),
        PostAnswer.objects.filter(user__in=ids)
        .values_list("user")
        .annotate(Count("pk"), Max("answered_at")),
        FixPointerEnd.objects.filter(user__in=ids).values_list("user").annotate(Count("pk")),
        MoreAdsAsk.objects.filter(user__in=ids)
        .values_list("user")
        .annotate(Count("pk"), Max("answered_at")),
        CardPage.objects.filter(user__in=ids).values_list("user").annotate(Count("pk")),
        Card.objects.filter(user__in=ids)
        .values_list("user")
        .annotate(Count("pk"), Max("saved_at"), Max("paid_at"), Max("failed_at")),
    ):
        for pk, *more in counted.order_by():
            facts[pk] += [counted.model.__name__, *more]
    return {
        pk: f"in-the-app:{pk}:{sha256(repr(its).encode()).hexdigest()}" for pk, its in facts.items()
    }


@lru_cache
def _code() -> str:
    """What this package's code is, so that a deploy that tells things in other words keeps
    nothing told in the old ones."""
    files = sorted(Path(__file__).parent.glob("*.py"))
    return sha256(b"".join(one.read_bytes() for one in files)).hexdigest()


def on_videos(videos: Iterable[SentVideo]) -> list[OnAVideo]:
    """What was done on the videos staff sent, by day, person and video, oldest first."""
    found = []
    for video in videos:
        its: dict[tuple[date, str], list[Row]] = defaultdict(list)
        for row in video.rows:
            its[day_of(row.at), row.viewer].append(row)
        answers = {(day_of(one.answered_at), one.viewer): one for one in video.answers}
        for key in {*its, *answers}:
            rows, answer = its[key], answers.get(key)
            times = [one.at for one in rows if one.kind in _DONE_ON_A_VIDEO]
            times += [answer.answered_at] if answer else []
            if times:
                words = story.on_a_video(video.name, rows, answer)
                found.append(OnAVideo(min(times), max(times), words))
    return sorted(found, key=lambda one: one.at)


def _counts(came: list[Came], today: date) -> dict[str, int]:
    def reached(key: str) -> int:
        return sum(any(one.key == key and one.at for one in its.person.steps) for its in came)

    return {
        "shops": len(came),
        "finished": sum(one.person.ads_finished > 0 for one in came),
        "tapped": reached("card_tapped"),
        "saved": reached("card_saved"),
        "today": sum(
            one.on_now is not None or (one.newest is not None and day_of(one.newest) == today)
            for one in came
        ),
    }


def _row(came: Came, found: Everything, today: date) -> dict[str, Any]:
    email = timeline.email_of(came.person.user)
    visits = [one for one in came.real if day_of(one.start) == came.day]
    lines = _lines(came, visits)
    now = came.on_now
    return {
        "key": came.shop.key,
        "name": came.shop.name,
        "email": email if email != came.shop.name else "",
        "finished_ads": came.person.ads_finished,
        "how_far": how_far(came.person),
        "on_now_since": time_of_day(now.start) if now else None,
        "day": _day(came.day, today) if came.day else "No real visit yet",
        "lines": lines[:LINES],
        "more": max(len(lines) - LINES, 0),
        "visits": _visits(came, today),
        "warnings": other_shops(came.shop, found, {one for its in visits for one in its.browsers}),
    }


def how_far(person: timeline.Person) -> dict[str, Any]:
    """The furthest step it reached, and whether that is one about money."""
    step = _furthest(person)
    if step is None:
        return {"words": "", "money": False}
    return {"words": _HOW_FAR.get(step.key, step.label), "money": step.key in _MONEY}


def _furthest(person: timeline.Person) -> timeline.Step | None:
    return next(
        (one for one in reversed(person.steps) if one.at and one.key not in _NOT_HOW_FAR), None
    )


def where_it_stands(person: timeline.Person) -> str:
    """The same in a line of an email: "Where it stands: 1 ad made · got as far as watching its
    ad · no card."."""
    furthest = _furthest(person)
    reached = {one.key for one in person.steps if one.at}
    said = [count(person.ads_finished, "ad") + " made" if person.ads_finished else "no ad made"]
    if furthest and furthest.key not in _MONEY:
        said.append(f"got as far as {_GOT_TO[furthest.key]}")
    card = next((words for key, words in _CARD if key in reached), "no card")
    return f"Where it stands: {' · '.join([*said, card])}."


def _lines(came: Came, visits: list[Look]) -> list[dict[str, str]]:
    """What the day's visits and the day's looks at sent videos were, newest first."""

    def line(at: datetime, kind: str, tag: str, words: str) -> dict[str, str]:
        return {"at": time_of_day(at), "kind": kind, "tag": tag, "words": words}

    on_now, first = came.on_now, []
    if on_now:
        if told := came.newest_told:
            first.append(line(told[0], "now", "now", told[1]))
        first.append(line(on_now.start, "visit", "this visit so far", on_now.sentence))
    rest = [
        (one.start, line(one.start, "visit", _length(one), one.sentence))
        for one in visits
        if one is not on_now
    ]
    rest += [
        (one.at, line(one.at, "video", "video you emailed", one.words))
        for one in came.on_videos
        if day_of(one.at) == came.day
    ]
    return first + [one for _, one in sorted(rest, key=lambda pair: pair[0], reverse=True)]


def _length(visit: Look) -> str:
    """From its first to its last moment, and how much of that it was on their screen, where that
    is another number: "18 min · 4 on screen", "56 s · 9 s on screen"."""
    whole = visit.end - visit.start
    if not whole:
        return ""
    on_screen = visit.on_screen
    said = about(whole)
    if on_screen is None or not (
        whole - on_screen >= timedelta(minutes=1) or on_screen < whole / 2
    ):
        return said
    seen = about(on_screen)
    # A bare number reads as minutes, so only minutes beside minutes go without their unit.
    both_minutes = said.split()[1:] == seen.split()[1:] == ["min"]
    return f"{said} · {seen.split()[0] if both_minutes else seen} on screen"


def about(length: timedelta) -> str:
    """In whole minutes from a minute on: "39 s", "18 min", "1 h 5 min"."""
    if length < timedelta(minutes=1):
        return duration(length)
    return duration(timedelta(minutes=round(length / timedelta(minutes=1))))


def _visits(came: Came, today: date) -> str:
    """ "4 real visits on 2 days · before today: Dec 22", and the quick looks since."""
    said = []
    days = sorted({day_of(one.start) for one in came.real})
    if came.real:
        many = count(len(came.real), "real visit")
        said.append(f"{many} on {count(len(days), 'day')}" if len(came.real) > 1 else many)
    before = [one for one in days if came.day and one < came.day]
    if before:
        said.append(f"before {'today' if came.day == today else 'that'}: {short_day(before[-1])}")
    last = came.real[-1].start if came.real else None
    quick = [one for one in came.looks if not one.real]
    if since := [one for one in quick if last is None or one.start > last]:
        looks = count(len(since), "quick look")
        said.append(f"{looks}{' since' if last else ''}, last {_when(since[-1].start, today)}")
    return " · ".join(said)


def other_shops(shop: Shop, found: Everything, viewers: set[str]) -> list[str]:
    """That one of these browsers of the shop's is another shop's too."""
    if not viewers:
        return []
    return [
        f"This browser also {verb} {whose(other['name'])} account ({moment(did['at'])})"
        for other in story.also_of(viewers, shops.other_shops(shop, found, viewers))
        for did in other["did"]
        if (verb := {shops.MADE: "made", shops.USED: "used"}.get(did["what"]))
    ]


def _never_started(found: Everything, today: date) -> list[dict[str, Any]]:
    """The shops that opened their own link and have no account, the newest open first."""
    opened = [
        (shop.waiting["last_seen_at"], shop)
        for shop in found.listed
        if shop.waiting and shop.waiting["stopped_at"] == "link_opened"
    ]
    opened.sort(key=lambda pair: pair[0], reverse=True)
    return [
        {
            "key": shop.key,
            "name": shop.name,
            "email": shop.email if shop.email != shop.name else "",
            "opened": _when(at, today),
        }
        for at, shop in opened
    ]


def _day(day: date, today: date) -> str:
    if day == today:
        return "Today"
    if day == today - timedelta(days=1):
        return "Yesterday"
    return f"{day:%a} {short_day(day)}"


def _when(at: datetime, today: date) -> str:
    return f"today, {time_of_day(at)}" if day_of(at) == today else moment(at)
