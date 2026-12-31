"""Emails to staff about each real visit of a shop to the app (story.Time.real), so the app owner
can follow it as it happens: one when the shop comes, one while it stays whenever there is
something new (at most every 5 minutes, and while it is away only for what it did itself), and one
when it has left. A quick look, staff's own looks and staff's own accounts mail nothing.

`send_due` runs every minute from Celery beat (activity/tasks.py), after the email about a new
account, which is the first email of the visit the account was made in. An `activity.Mailed` row
keyed by when the visit began makes each go once."""

import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone

from chat.models import Message

from . import in_the_app, sittings, staff_looks, story, stuck_alerts, timeline
from .models import Mailed, Row, Visit
from .shops import Everything, Shop
from .staff_mail import SIGNED_UP
from .words import count, day_of, short_day, small, time_of_day

logger = logging.getLogger(__name__)

HERE = "visit_here"
STILL_HERE = "visit_still_here"
LEFT = "visit_left"
KINDS = (HERE, STILL_HERE, LEFT)
# The row that says the first run is done: before it, every visit already there was only marked.
_FIRST_RUN = "visit_first_run"
# At most this many visit emails a Pacific day, counted apart from the watch emails and the stuck
# alerts.
DAILY_CAP = 60
EVERY = timedelta(minutes=5)
# A visit found later than this after it began is told only once it is over.
FOUND_WITHIN = timedelta(minutes=60)
LOOK_BACK = timedelta(hours=24)
# An account with nothing for longer than this has no visit going on or just over.
_RECENT = timedelta(minutes=20)
_JUST_BEFORE = timedelta(minutes=60)
_CHECKED = "visit-mail:checked"
_NAME, _SUBJECT = 60, 80
_MOST_WHILE_AWAY = 5


def send_due(*, now: datetime | None = None) -> None:
    """Mails staff every visit email that is due. On the first run, and while ACTIVITY_ALERTS is
    off, the visits already there are only marked, so none of them is mailed later."""
    now = now or timezone.now()
    first_run = not Mailed.objects.filter(kind=_FIRST_RUN).exists()
    checked = None if first_run else cache.get(_CHECKED)
    since = max(checked or now - LOOK_BACK, now - LOOK_BACK) - _RECENT
    shops = _Shops()
    for user in _with_something(since, now):
        try:
            _send(user, shops, now, only_mark=first_run or not settings.ACTIVITY_ALERTS)
        except Exception:  # One shop's page that can't be read holds back no other's email.
            logger.exception("Couldn't mail staff about the visits of account %s", user.pk)
    cache.set(_CHECKED, now, None)
    if first_run:
        stuck_alerts.claim(None, _FIRST_RUN, "", sent=False, now=now)


def _with_something(since: datetime, now: datetime) -> Iterable[User]:
    """The shops' accounts with a visit or something they did since then."""
    pks = {
        *Visit.objects.filter(last_seen_at__gte=since).values_list("user", flat=True),
        *Row.objects.filter(user__isnull=False, at__gte=since).values_list("user", flat=True),
        *Message.objects.filter(role=Message.Role.USER, created_at__gte=since).values_list(
            "session__owner", flat=True
        ),
    }
    if not pks:
        return []
    return timeline.shops().filter(pk__in=pks - staff_looks.own_accounts(), date_joined__lte=now)


class _Shops:
    """The shops, read only once an email needs them."""

    found: Everything | None = None

    def of(self, user: User) -> tuple[Everything, Shop]:
        self.found = self.found or Everything()
        return self.found, self.found.account_shop[user.pk]


def _send(user: User, shops: _Shops, now: datetime, *, only_mark: bool) -> None:
    found = timeline.gathered(user)
    mailed = list(Mailed.objects.filter(user=user, kind__in=KINDS).order_by("at", "pk"))
    earlier: _Visit | None = None
    for time in (part for one in story.visits(found) for part in _parts(one, found, mailed)):
        its = [one for one in mailed if time.start <= _began(one) <= time.end]
        visit = _Visit(user, found, time, earlier, its, shops, now)
        if time.end >= now - LOOK_BACK:
            if only_mark:
                visit.mark()
            elif time.real:
                visit.send()
        if time.real:
            earlier = visit


def _parts(
    time: story.Time, found: timeline.Gathered, mailed: list[Mailed]
) -> Iterator[story.Time]:
    """This visit, and what came of it after the email that it was over: a page that lost its
    connection sends what it did meanwhile once it is back. That is a visit of its own."""
    yield time
    left = next(
        (one for one in mailed if one.kind == LEFT and time.start <= _began(one) <= time.end), None
    )
    if left and left.sent and left.at < time.end:
        for one in story.visits(found, since=left.at):
            if one.start <= time.end:
                yield from _parts(one, found, mailed)


def _began(mailed: Mailed) -> datetime:
    return datetime.fromisoformat(mailed.key.partition("|")[0])


@dataclass
class _Visit:
    """One time a shop came, with the emails that went about it."""

    user: User
    found: timeline.Gathered
    time: story.Time
    # The real visit before it.
    earlier: _Visit | None
    mailed: list[Mailed]
    shops: _Shops
    now: datetime

    def mark(self) -> None:
        for kind in (HERE, LEFT):
            stuck_alerts.claim(self.user, kind, self._key, sent=False, now=self.now)

    def send(self) -> None:
        if self._went(LEFT):
            return
        if self.now >= self.time.end + story.AWAY:
            self._left()
        elif self._made_their_account or self._went(HERE):
            self._still_here()
        elif self.now - self.time.start <= FOUND_WITHIN:
            self._here()

    # --- When it comes ---

    def _here(self) -> None:
        things = self._things()
        found, shop = self.shops.of(self.user)
        email = timeline.email_of(self.user)
        who = self._name if shop.name == email else f"{self._name} ({email})"
        device = next((one.device for one in self.time.span.visits), "")
        lines = [
            f"{who} came into the app at {time_of_day(self.time.start)}"
            f"{f', on a {device}' if device else ''}. {self._last_real_visit()}",
            *self._on_the_videos("Just before, on the video you emailed:"),
            *self._while_it_was_away(),
            *(["In the app so far:", *_told(things)] if things else []),
            in_the_app.where_it_stands(self.found.person),
            *in_the_app.other_shops(shop, found, self.time.browsers),
            f"See it live: {self._page}",
        ]
        self._mail(HERE, self._key, f"{self._name} is in the app now", lines, things)

    def _last_real_visit(self) -> str:
        if self.earlier is None:
            return ""
        came = self.earlier.time.start
        last, today = day_of(came), day_of(self.time.start)
        before = self.time.start - came
        if last == today:
            when = f"earlier that day, at {time_of_day(came)}"
        elif before < timedelta(hours=12):  # Midnight came between: no day went by.
            when = f"{in_the_app.about(before)} before, on {short_day(last)} at {time_of_day(came)}"
        else:
            when = f"{short_day(last)}, {count((today - last).days, 'day')} ago"
        if _made(self.user, self.earlier.time):
            return f"This is its first real visit since it signed up: {when}."
        return f"Its last real visit was {when}."

    def _while_it_was_away(self) -> list[str]:
        """The last of what the agent and the app did after the shop had left its visit before
        this one, which no email told."""
        before = self.earlier
        if before is None or self.time.start - before.time.end > LOOK_BACK:
            return []
        since = max([before.time.end, *(one.at for one in before._emails() if one.kind != LEFT)])
        done = [
            one
            for one in before._things()
            if one.news and one.who != "shop" and since < one.at < self.time.start
        ]
        return ["While it was away:", *_told(done[-_MOST_WHILE_AWAY:])] if done else []

    # --- While it stays ---

    def _still_here(self) -> None:
        went = [one.at for one in self._emails()]
        if not went or min(went) - self.time.start > FOUND_WITHIN:
            return
        last, gone = max(went), self.time.gone_since(self.now)
        if self.now - last < EVERY or (gone and self.time.closed):
            return
        things = self._things()
        told = cache.get(self._kept_as)
        if told is None:
            # Nothing says what the last email told: what was there by then. The one about a new
            # account tells of nothing after it was made.
            if not self.mailed:
                last = self.user.date_joined
            told = {one.id: one.same for one in things if one.at <= last}
        new = [one for one in things if told.get(one.id) != one.same]
        # With the shop away, what only the agent or the app did waits for the next email. A
        # browser that lets no visit be kept says nothing of being away.
        away = gone and self.time.on_screen is not None
        if not any(one.news and (one.who == "shop" or not away) for one in new):
            return
        # A look away is known only once they are back, so one may be from before that email.
        new = [one for one in new if not one.away or one.at > last]
        where = f"away from the tab since {time_of_day(gone)}" if gone else "on the page"
        lines = [
            f"New since {time_of_day(last)}:",
            *_told(new),
            f"Right now: {where}.",
            f"See it live: {self._page}",
        ]
        subject = f"{self._name}, still in the app: {self._in_a_few_words(new)}"
        many = sum(one.kind == STILL_HERE for one in self.mailed)
        self._mail(STILL_HERE, f"{self._key}|{many + 1}", subject, lines, things)

    def _emails(self) -> list[Mailed]:
        """The emails that went about this visit, the one about its new account among them."""
        if not self._made_their_account:
            return self.mailed
        return [*self.mailed, *Mailed.objects.filter(user=self.user, kind=SIGNED_UP)]

    def _in_a_few_words(self, new: list[story.Thing]) -> str:
        """What the shop did, else that the agent answered, else what the app did."""
        ids = {one.id for one in new}
        if did := sittings.did(
            [one for one in self.time.lines if one.id in ids and one.by == "owner"]
        ):
            return ", ".join(did)
        last = {one.who: one for one in new if one.news}
        if "shop" in last:
            return small(last["shop"].words)
        return "the agent answered" if "agent" in last else small(last["app"].what)

    # --- When it has left ---

    def _left(self) -> None:
        time, whole = self.time, self.time.end - self.time.start
        stayed = in_the_app.about(whole) if whole >= timedelta(seconds=1) else ""
        how_long = f" In the app {stayed}" if stayed else ""
        if how_long and time.on_screen is not None:
            how_long += f", on its screen {in_the_app.about(time.on_screen)}"
        lines = [
            f"{self._name} left at {time_of_day(time.end)}.{f'{how_long}.' if how_long else ''}",
            f"The whole visit: {small(time.sentence)}.",
            *self._on_the_videos("Before it, on the video you emailed:"),
            in_the_app.where_it_stands(self.found.person),
            f"Everything it did: {self._page}",
        ]
        chat = next((one.session for one in reversed(time.lines) if one.session), None)
        if chat in self.found.chats:
            lines.append(f"The chat: {_base()}/chats/{chat}")
        after = f" after {stayed}" if stayed else ""
        subject = f"{self._name} left{after}: {small(time.sentence)}"
        self._mail(LEFT, self._key, subject, lines)

    # --- What they share ---

    @property
    def _key(self) -> str:
        """When it began, as its first email says it: something older recorded late moves that."""
        began = _began(self.mailed[0]) if self.mailed else self.time.start
        return began.isoformat()

    @property
    def _kept_as(self) -> str:
        return f"visit-mail:told:{self.user.pk}:{self._key}"

    @property
    def _made_their_account(self) -> bool:
        return _made(self.user, self.time)

    @property
    def _name(self) -> str:
        return stuck_alerts.cut(self.shops.of(self.user)[1].name, _NAME)

    @property
    def _page(self) -> str:
        return f"{_base()}/activity/{self.user.pk}"

    def _went(self, kind: str) -> bool:
        return any(one.kind == kind for one in self.mailed)

    def _things(self) -> list[story.Thing]:
        return story.things_told(self.time, self.found.chats)

    def _on_the_videos(self, head: str) -> list[str]:
        """What was done on the videos staff sent it, in the hour before it came."""
        since, until = self.time.start - _JUST_BEFORE, self.time.start
        done = in_the_app.on_videos(
            replace(
                one,
                rows=[row for row in one.rows if since <= row.at < until],
                answers=[its for its in one.answers if since <= its.answered_at < until],
            )
            for one in self.shops.of(self.user)[1].videos
        )
        return [head, *(f"{time_of_day(one.at)} · {one.words}" for one in done)] if done else []

    def _mail(
        self,
        kind: str,
        key: str,
        subject: str,
        lines: list[str],
        things: Iterable[story.Thing] = (),
    ) -> None:
        stuck_alerts.send_capped(
            self.user,
            kind,
            key,
            subject=stuck_alerts.cut(subject, _NAME + _SUBJECT),
            lines=lines,
            now=self.now,
            switched_on=True,
            kinds=KINDS,
            what="visit emails",
            cap=DAILY_CAP,
        )
        told = {one.id: one.same for one in things}
        cache.set(self._kept_as, told, LOOK_BACK.total_seconds())


def _made(user: User, time: story.Time) -> bool:
    """Whether the account was made in this visit."""
    return time.start <= user.date_joined <= time.end


def _told(things: Iterable[story.Thing]) -> list[str]:
    return [f"{time_of_day(one.at)} · {one.words}" for one in things]


def _base() -> str:
    return settings.PUBLIC_APP_URL.rstrip("/")
