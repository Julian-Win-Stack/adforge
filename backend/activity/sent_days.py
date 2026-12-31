"""Staff's By day tab: the videos Julian sent on each Pacific day, and what each shop did with
that day's videos and no other. A video's day is that of the first email that held its link.
Shops, their videos and what counts as an open are the Shops tab's (shops.py). Every sentence on
the page is made here."""

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from chat.sharing import watch_link
from outreach import chats
from outreach.models import Draft, Mailbox, OutreachThread

from .models import Row, SharedAnswer
from .shops import (
    Everything,
    SentVideo,
    Shop,
    app_line,
    trouble_with,
    watched_by,
    watched_line,
)
from .words import PACIFIC, duration

# In the order the page shows them.
COUNTS = ("sent", "opened", "watched", "end", "pressed_download", "answered", "started_after")
_PRESSED = {
    Row.Kind.SHARED_DOWNLOAD: "downloaded",
    Row.Kind.SHARED_LOCKED: "pressed Download, no card",
}
# An email's time is Gmail's, and a Send's our own.
_CLOCKS_APART = timedelta(minutes=2)


@dataclass
class _Sent:
    """What one shop was sent on one day: `shop` holds that day's videos alone."""

    shop: Shop
    # Which of the days it was sent videos on this is, counting from 1.
    nth: int
    # The day's first email to it.
    at: datetime
    thread: OutreachThread
    by_hand: bool

    @property
    def first_open(self) -> tuple[datetime, SentVideo] | None:
        """When it first opened one of the day's videos, and which."""
        opens = [(row.at, one) for one in self.shop.videos for row in one.rows]
        opens += [(said.answered_at, one) for one in self.shop.videos for said in one.answers]
        return min(opens, key=lambda pair: (pair[0], pair[1].link.pk), default=None)

    @property
    def started_after(self) -> timedelta | None:
        """How long after the email its account was made."""
        joined = self.shop.person.user.date_joined if self.shop.person else None
        return joined - self.at if joined and joined > self.at else None

    def counts(self) -> dict[str, bool]:
        groups = self.shop.groups()
        return {
            "sent": True,
            "opened": "opened" in groups,
            "watched": "watched" in groups,
            "end": "end" in groups,
            "pressed_download": any(one.of(kind) for one in self.shop.videos for kind in _PRESSED),
            "answered": "answered" in groups,
            "started_after": self.started_after is not None,
        }


def by_day(base_url: str) -> dict[str, Any]:
    """GET /api/activity/shops/days/: every day Julian sent a video, newest first."""
    found = Everything()
    sent = _by_day(found)
    began = _day_of(found.began.opens)
    return {
        "days": [_day(day, sent[day], began, base_url) for day in sorted(sent, reverse=True)],
        "no_email": _no_email(found),
    }


def _by_day(found: Everything) -> dict[date, list[_Sent]]:
    was_drafted = _drafted()
    days: dict[date, list[_Sent]] = defaultdict(list)
    for shop in found.listed:
        its: dict[date, list[SentVideo]] = defaultdict(list)
        for one in shop.videos:
            # A thread that came in since the threads were read is there on the next look.
            if one.emailed_at and one.first_thread in found.threads:
                its[_day_of(one.emailed_at)].append(one)
        for nth, day in enumerate(sorted(its), start=1):
            videos = sorted(its[day], key=_in_their_order)
            at, first = min(
                ((one.sent_at, one) for one in videos), key=lambda pair: (pair[0], pair[1].link.pk)
            )
            assert first.first_thread is not None
            days[day].append(
                _Sent(
                    shop=replace(shop, videos=videos),
                    nth=nth,
                    at=at,
                    thread=found.threads[first.first_thread],
                    by_hand=not all(map(was_drafted, videos)),
                )
            )
    return days


def _in_their_order(video: SentVideo) -> tuple[int, int, int]:
    shown = video.link.attachment
    return shown.ad or 0, shown.scene or 0, video.link.pk


def _drafted() -> Callable[[SentVideo], bool]:
    """Whether a draft on To send sent a video's first email, by its link and thread."""
    began: dict[tuple[int, str], list[datetime]] = defaultdict(list)
    for thread, text, sends, made_at in Draft.objects.filter(state=Draft.State.SENT).values_list(
        "thread_id", "text", "sends", "made_at"
    ):
        # One from before each Send was kept says only that it was written before it went.
        went = [(one["text"], datetime.fromisoformat(one["at"])) for one in sends]
        for words, at in went or [(text, made_at)]:
            for token in chats.watch_tokens(words):
                began[thread, token].append(at)

    def was(video: SentVideo) -> bool:
        times = began.get((video.first_thread or 0, video.link.token), [])
        return any(at - _CLOCKS_APART <= video.sent_at for at in times)

    return was


# --- One day ---


def _day(day: date, sent: list[_Sent], began: date, base_url: str) -> dict[str, Any]:
    counts = Counter(name for one in sent for name, holds in one.counts().items() if holds)
    opened = [(one.first_open[0], one) for one in sent if one.first_open]
    not_opened = [one for one in sent if not one.first_open]
    opened.sort(key=lambda pair: (_place(pair[1]), pair[0], pair[1].shop.key))
    not_opened.sort(key=lambda one: (one.shop.person is None, one.at, one.shop.key))
    return {
        "day": day.isoformat(),
        "name": f"{day:%a %b} {day.day}",
        "counts": {name: counts[name] for name in COUNTS},
        "note": (f"Opens were not recorded before {_short(began)}." if day < began else ""),
        "opened": [_opened_row(one, base_url) for _, one in opened],
        "not_opened": [_row(one) | {"app": _app(one, short=True)} for one in not_opened],
    }


def _place(sent: _Sent) -> int:
    """How far the shop got, the furthest first."""
    counts = sent.counts()
    furthest = ("answered", "pressed_download", "end", "watched")
    return next((place for place, name in enumerate(furthest) if counts[name]), len(furthest))


def _row(sent: _Sent) -> dict[str, Any]:
    box = sent.thread.mailbox
    where = (
        "Instantly"
        if box.kind == Mailbox.Kind.INSTANTLY
        else f"Gmail · {box.address.partition('@')[0]}"
    )
    return {
        "key": sent.shop.key,
        "name": sent.shop.name,
        "reason": sent.shop.reason,
        "nth": sent.nth,
        "typed_by_hand": sent.by_hand,
        "sent": f"{_clock(sent.at)} · {where}",
    }


def _opened_row(sent: _Sent, base_url: str) -> dict[str, Any]:
    return _row(sent) | {
        "did": _did(sent.shop),
        "first_open": _first_open(sent),
        "app": _app(sent),
        "thread": sent.thread.open_url or None,
        "links": [
            {"name": one.name, "page": watch_link(base_url, one.link)} for one in sent.shop.videos
        ],
    }


def _did(shop: Shop) -> dict[str, Any]:
    """What it did with the day's videos: `words` in bold, then `more`."""
    line = watched_line(shop) | {"warn": False}
    more = watched_by(shop)
    if trouble := trouble_with(shop.videos):
        if shop.plays:
            more.append(trouble)
        else:
            line |= {"words": trouble, "warn": True}
    if shop.answers:
        more.append(_answered(shop.answers[0]))
    elif "saw_question" in shop.groups():
        more.append("saw the question, didn't answer")
    more += [words for kind, words in _PRESSED.items() if any(one.of(kind) for one in shop.videos)]
    return line | {"more": more}


def _answered(answer: SharedAnswer) -> str:
    if answer.answer == SharedAnswer.Answer.OWN_WORDS:
        return f"answered “{answer.text}”"
    said = f"answered “{SharedAnswer.Answer(answer.answer).label}”"
    return f"{said} and wrote “{answer.text}”" if answer.text else said


def _first_open(sent: _Sent) -> dict[str, Any]:
    """When it first opened one of the day's videos, how long after that one's email, and on
    what."""
    assert sent.first_open is not None
    at, video = sent.first_open
    rows = sent.shop.rows
    devices = [
        f"a {one}"
        for one in dict.fromkeys(
            row.details.get("device") for row in sorted(rows, key=lambda row: (row.at, row.pk))
        )
        if one
    ]
    opens = sum(len(one.of(Row.Kind.SHARED_OPENED)) for one in sent.shop.videos)
    more = [f"on {' and '.join(devices)}"] if devices else []
    if opens > 1:
        more.append(f"opened {opens} times")
    same_day = _day_of(at) == _day_of(sent.at)
    return {
        "at": _clock(at) if same_day else f"{_short(_day_of(at))}, {_clock(at)}",
        "after": f"{_length(at - video.sent_at)} after"
        if at >= video.sent_at
        else "before this email",
        "more": more,
    }


def _app(sent: _Sent, *, short: bool = False) -> dict[str, str] | None:
    """Where the shop is in the app: `words`, then `bold`, then `after`. `short`: only for one
    that has an account."""
    person = sent.shop.person
    if short and person is None:
        return None
    line = app_line(sent.shop) | {"after": ""}
    if person is None or short:
        return line
    if started := sent.started_after:
        line["words"] = line["words"].replace(
            "In the app", f"Started in the app {_length(started)} after", 1
        )
    elif person.last_seen_at is None or person.last_seen_at < sent.at:
        line["after"] = "not since this email"
    return line


# --- Videos on no day ---


def _no_email(found: Everything) -> dict[str, Any]:
    """The videos whose link was made for a shop, but no email with it was found: how many, and
    for each shop and day their links were made, newest first."""
    named = [
        (shop.key, shop.name, one) for shop in found.listed for one in shop.videos if one.given
    ]
    named += [(str(one.session.pk), name, one) for name, one in found.left_out if one.given]
    groups: dict[tuple[date, str], tuple[str, list[SentVideo]]] = {}
    for key, name, one in named:
        if one.emailed_at is None:
            groups.setdefault((_day_of(one.link.made_at), key), (name, []))[1].append(one)
    return {
        "videos": sum(len(videos) for _, videos in groups.values()),
        "shops": [
            {
                "name": name,
                "made": _short(made),
                "videos": len(videos),
                "opened": sum(one.opened for one in videos),
            }
            for (made, _), (name, videos) in sorted(
                groups.items(), key=lambda group: (-group[0][0].toordinal(), group[1][0])
            )
        ],
    }


# --- Times, as Julian reads them ---


def _day_of(when: datetime) -> date:
    return when.astimezone(PACIFIC).date()


def _short(day: date) -> str:
    return f"{day:%b} {day.day}"


def _clock(when: datetime) -> str:
    """ "3:48 PM"."""
    local = when.astimezone(PACIFIC)
    return f"{local:%I:%M %p}".lstrip("0")


def _length(length: timedelta) -> str:
    """A length of time in whole minutes: "1 h 8 min"."""
    minutes = length // timedelta(minutes=1)
    return duration(timedelta(minutes=minutes)) if minutes else "under a minute"
