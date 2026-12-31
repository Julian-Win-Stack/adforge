"""Reading what a person did in the app (spec #1766, "Read API"): everyone's twelve main
steps, one person's timeline, and the sign-up and shared links with their opens.

The timeline joins two sources: what the app already saves (accounts, chats, messages,
Ideas cards, ads, shared links, card pages and cards, asks for more ads), so the past shows
from day one, and the `activity` app's own records (visits and rows) from the day it began.
Every row carries a full plain-word `label` made here, so the page and an agent read the
same words.

`people` computes steps for many accounts at once in a fixed handful of queries; other code
(the staff emails) calls it outside a request."""

import uuid
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from django.contrib.auth.models import User
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Count, Exists, F, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Substr
from django.utils import timezone

from accounts.auth import MACHINE_USERNAME
from accounts.models import (
    INVITE_LIFETIME,
    Card,
    CardPage,
    Invite,
    MoreAdsAsk,
    PendingSignUp,
    SignUpLink,
)
from chat import messages
from chat.models import Attachment, Message, OtherProduct, Session, SharedVideo
from chat.sharing import watch_link
from jobs.models import Job, OwnerQuestion, PlanCard, ProducedItem
from outreach import sorting
from outreach.models import Mailbox, OutreachMessage, OutreachThread, ShopLink

from . import box_steps, folding, shared_question, sittings, staff_looks, videos, words
from .lines import ALL_SHARED, Line
from .lines import SHARED_KINDS as SHARED_KINDS
from .models import FixPointerEnd, Mailed, PostAnswer, Row, ScreenPart, SharedAnswer, Visit
from .words import PACIFIC as PACIFIC
from .words import clock as clock
from .words import duration as duration
from .words import moved as moved
from .words import pacific as pacific
from .words import played_to as played_to
from .words import row_words as row_words
from .words import shared_words as shared_words
from .words import video_name as video_name

# A visit with no call for this long is read as ended at its last call.
LIVE = timedelta(seconds=90)
# A return: starting this long after the first finished ad and after the last visit or action.
AWAY = timedelta(minutes=30)
# Rows that are no own action for came_back: signing in is how a shop comes back, a page left
# open reports these by itself, and anyone can try to sign in.
NOT_ACTIONS = (
    Row.Kind.SIGNED_IN,
    Row.Kind.SIGNED_OUT,
    Row.Kind.SIGN_IN_FAILED,
    Row.Kind.RESET_ASKED,
    Row.Kind.PASSWORD_SET,
    Row.Kind.PAGE_LOADED,
    Row.Kind.PAGE_SHOWN,
    Row.Kind.SEEN,
    Row.Kind.APP_ERROR,
    Row.Kind.SLOW_CALL,
    Row.Kind.OFFLINE,
)
# How much later than it happened a press can be stamped: its own way to the server.
_LATE = timedelta(seconds=1)
# An open page calls every 30 seconds.
_NEXT_CALL = timedelta(seconds=35)
# What the server saves the moment a button is pressed.
_DONE_BY_A_PRESS = {
    "signed_up",
    "signed_in",
    "signed_out",
    "sign_in_failed",
    "reset_asked",
    "password_set",
    "chat_opened",
    "chat_hidden",
    "message",
    "idea_picked",
    "fixes_sent",
    "sent_now",
    "question_answered",
    "post_answer",
    "link_made",
    "link_stopped",
    "card_tapped",
    "more_ads_asked",
}
DEFAULT_LIMIT = 500
MOST_LIMIT = 2000
TEXT_LIMIT = 300
NESTED = 50

STEPS: Sequence[tuple[str, str]] = (
    ("signed_up", "Signed up"),
    ("first_message", "First message"),
    ("ideas_shown", "Ideas shown"),
    ("idea_picked", "Idea picked"),
    ("ad_finished", "Ad finished"),
    ("watched", "Watched"),
    ("took_it", "Downloaded or shared"),
    ("came_back", "Came back"),
    ("offer_seen", "Saw the offer"),
    ("card_tapped", "Tapped the card button"),
    ("card_saved", "Card saved"),
    ("paid", "Paid"),
)
# A shop with its own link (ticket #2016) starts with these instead of signing up: Make my ad
# makes its account.
SHOP_LINK_STEPS: Sequence[tuple[str, str]] = (
    ("link_sent", "Link sent"),
    ("link_opened", "Link opened"),
    ("started", "Started"),
    *(step for step in STEPS if step[0] != "signed_up"),
)
# Steps only the new records can show, and the step each could not have been recorded
# before: with no time and that step earlier than recording, the answer is not known.
_NEEDS_RECORDS = {
    "watched": "ad_finished",
    "took_it": "ad_finished",
    "came_back": "ad_finished",
    "offer_seen": "signed_up",
}


def recorded_from(migration: str = "0001_initial") -> datetime:
    """When the activity app began recording: the time its first migration was applied. With
    `migration`, the one that a kind of row came with."""
    applied = (
        MigrationRecorder.Migration.objects.filter(app="activity", name=migration)
        .values_list("applied", flat=True)
        .first()
    )
    return applied or timezone.now()


@dataclass(frozen=True)
class Step:
    key: str
    label: str
    at: datetime | None
    took_seconds: int | None
    # False when the step has no time and may have happened before recording began.
    known: bool

    def as_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "at": self.at,
            "took_seconds": self.took_seconds,
            "known": self.known,
        }


@dataclass
class Person:
    """One account that is not staff, with its twelve steps and how it uses the app."""

    user: User
    joined_by: str | None
    last_seen_at: datetime | None
    on_now: bool
    device: str | None
    visits: int
    days: int
    chats: int
    ads_finished: int
    steps: list[Step]
    shop_link: ShopLink | None = None
    reply: OutreachMessage | None = None
    letter: OutreachMessage | None = None

    @property
    def stopped_at(self) -> str | None:
        """The last step in the list that has a time."""
        return _stopped_at(self.steps)

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.user.pk,
            "email": email_of(self.user),
            "joined_at": self.user.date_joined,
            "joined_by": self.joined_by,
            "last_seen_at": self.last_seen_at,
            "on_now": self.on_now,
            "device": self.device,
            "visits": self.visits,
            "days": self.days,
            "chats": self.chats,
            "ads_finished": self.ads_finished,
            "steps": [step.as_json() for step in self.steps],
            "stopped_at": self.stopped_at,
            "shop": (
                shop_json(self.shop_link, self.shop_link.thread, self.reply, self.letter)
                if self.shop_link
                else None
            ),
        }


def _stopped_at(steps: list[Step]) -> str | None:
    reached = [step.key for step in steps if step.at is not None]
    return reached[-1] if reached else None


def shop_json(
    link: ShopLink | None,
    thread: OutreachThread | None,
    reply: OutreachMessage | None,
    letter: OutreachMessage | None,
) -> dict[str, Any]:
    """The shop, by the name its link was made for, the email thread Julian wrote to it in, the
    pile of its `reply` there, and the `letter` it answered a follow-up with."""
    return {
        "name": link.shop_name if link else str(thread),
        "switched_off": link is not None and link.switched_off_at is not None,
        "thread": (
            {
                "url": thread.open_url,
                "wrote_to": thread.shop_email,
                "from": (
                    "Instantly"
                    if thread.mailbox.kind == Mailbox.Kind.INSTANTLY
                    else f"Gmail, {thread.mailbox.address}"
                ),
                "reply": {"id": reply.pk, "pile": reply.pile} if reply else None,
                "letter": (
                    {"letter": letter.letter, "says": letter.letter_says, "at": letter.at}
                    if letter
                    else None
                ),
                "never_write": thread.never_write,
            }
            if thread
            else None
        ),
    }


def shop_links() -> QuerySet[ShopLink]:
    return ShopLink.objects.select_related("thread__mailbox")


def _replies(links: Iterable[ShopLink]) -> dict[int, OutreachMessage]:
    """The reply each link's row shows and can move, by the link's id."""
    listed = list(links)
    by_thread = sorting.shown_replies(
        [link.thread for link in listed if link.thread], no_first=True
    )
    return {link.pk: by_thread[link.thread_id] for link in listed if link.thread_id in by_thread}


def letters_of(threads: Iterable[OutreachThread | None]) -> dict[int | None, OutreachMessage]:
    """The newest letter each shop answered a follow-up with, by its thread's id."""
    lettered = OutreachMessage.objects.filter(
        thread__in=[thread for thread in threads if thread]
    ).exclude(letter="")
    return {one.thread_id: one for one in lettered.order_by("at", "pk")}


def _saw_link(facts: _Facts, link: ShopLink) -> None:
    facts.saw("link_sent", link.sent_at)
    facts.saw("link_opened", link.opened_at)
    facts.saw("started", link.started_at)


def not_started(began: datetime) -> list[dict[str, Any]]:
    """The shops with a link and no account yet, as `Person.as_json` gives a person: they have
    no account id, and were last seen when the link was first opened. And the shops that were
    never sent a link and answered a follow-up with a letter: they have no steps."""
    # A link only a draft on To send holds has not reached the shop.
    held = Q(sent_at=None, opened_at=None)
    rows = links_not_started(shop_links().filter(account=None).exclude(held), began)
    lettered = list(
        OutreachThread.objects.filter(
            Exists(OutreachMessage.objects.filter(thread=OuterRef("pk")).exclude(letter="")),
            ~Exists(ShopLink.objects.filter(thread=OuterRef("pk")).exclude(held, account=None)),
        ).select_related("mailbox")
    )
    by_thread = sorting.shown_replies(lettered, no_first=True)
    letters = letters_of(lettered)
    for thread in lettered:
        letter = letters[thread.pk]
        shop = shop_json(None, thread, by_thread.get(thread.pk), letter)
        rows.append(
            _no_account(thread.shop_email, letter.at, [], shop)
            | {"link": None, "thread": thread.pk}
        )
    return rows


def links_not_started(found: Iterable[ShopLink], began: datetime) -> list[dict[str, Any]]:
    """The rows of these links, which made no account yet."""
    rows = []
    links = list(found)
    replies = _replies(links)
    letters = letters_of([link.thread for link in links])
    for link in links:
        facts = _Facts()
        _saw_link(facts, link)
        steps = _steps(facts.first, began, SHOP_LINK_STEPS)
        shop = shop_json(link, link.thread, replies.get(link.pk), letters.get(link.thread_id))
        rows.append(
            _no_account(link.email, link.opened_at, steps, shop) | {"link": link.pk, "thread": None}
        )
    return rows


def _no_account(
    email: str, seen: datetime | None, steps: list[Step], shop: dict[str, Any]
) -> dict[str, Any]:
    return {
        "id": None,
        "email": email,
        "joined_at": None,
        "joined_by": None,
        "last_seen_at": seen,
        "on_now": False,
        "device": None,
        "visits": 0,
        "days": 0,
        "chats": 0,
        "ads_finished": 0,
        "steps": [step.as_json() for step in steps],
        "stopped_at": _stopped_at(steps),
        "shop": shop,
    }


def shops() -> QuerySet[User]:
    """Every account the Activity page covers: all but staff and the machine."""
    return User.objects.filter(is_staff=False).exclude(username=MACHINE_USERNAME)


@dataclass
class _Facts:
    """What one person's steps are read from, gathered for many people at once."""

    first: dict[str, datetime] = field(default_factory=dict)
    # Their own visits and actions, as (start, end), for came_back.
    acts: list[tuple[datetime, datetime]] = field(default_factory=list)
    # When their visits, rows and own messages started and ended: last seen and days.
    seen: list[tuple[datetime, datetime]] = field(default_factory=list)
    finished_ads: set[tuple[uuid.UUID, int]] = field(default_factory=set)
    chats: int = 0
    visits: int = 0
    newest_visit: Visit | None = None

    def saw(self, key: str, when: datetime | None) -> None:
        if when is not None and (key not in self.first or when < self.first[key]):
            self.first[key] = when


def people(users: Iterable[User] | None = None, *, now: datetime | None = None) -> list[Person]:
    """The steps and use of `users` (default: every shop), in the order given. A fixed
    handful of queries, however many people."""
    now = now or timezone.now()
    listed = list(users) if users is not None else list(shops().order_by("pk"))
    ids = [user.pk for user in listed]
    facts: dict[int, _Facts] = {pk: _Facts() for pk in ids}
    if not ids:
        return []

    for owner, created, deleted in Session.objects.filter(owner__in=ids).values_list(
        "owner_id", "created_at", "deleted_at"
    ):
        facts[owner].chats += 1
        facts[owner].acts += [(created, created)] + ([(deleted, deleted)] if deleted else [])
    # One staff wrote in the shop's chat is not the shop's.
    for owner, created, sent_now in Message.objects.filter(
        messages.not_by_staff(), session__owner__in=ids, role=Message.Role.USER
    ).values_list("session__owner_id", "created_at", "sent_now_at"):
        facts[owner].saw("first_message", created)
        facts[owner].seen.append((created, created))
        facts[owner].acts += [(created, created)] + ([(sent_now, sent_now)] if sent_now else [])
    for owner, shown, answered in PlanCard.objects.filter(session__owner__in=ids).values_list(
        "session__owner_id", "created_at", "answered_at"
    ):
        facts[owner].saw("ideas_shown", shown)
        facts[owner].saw("idea_picked", answered)
    for finished in _finished_ads_shown(Q(message__session__owner__in=ids)):
        facts[finished.owner].saw("ad_finished", finished.at)
        facts[finished.owner].finished_ads.add((finished.session, finished.ad))
    for one in Visit.objects.filter(user__in=ids).order_by("started_at"):
        mine = facts[one.user_id]
        mine.visits += 1
        mine.newest_visit = one
        mine.acts.append((one.started_at, one.ended_at or one.last_seen_at))
        mine.seen.append((one.started_at, one.last_seen_at))
    for user, kind, when, what, started_ in Row.objects.filter(user__in=ids).values_list(
        "user_id", "kind", "at", "details__what", "details__started"
    ):
        mine = facts[user]
        if kind not in NOT_ACTIONS:
            mine.acts.append((when, when))
        mine.seen.append((when, when))
        if kind == Row.Kind.PLAY and what == ProducedItem.Kind.FINISHED_AD:
            if started_ is not False:
                mine.saw("watched", when)
        elif kind == Row.Kind.DOWNLOAD and what == ProducedItem.Kind.FINISHED_AD:
            mine.saw("took_it", when)
        elif kind == Row.Kind.OFFER_SEEN:
            mine.saw("offer_seen", when)
    # Only a link the shop made itself: staff make links to send a shop its ads.
    for user, made in SharedVideo.objects.filter(
        made_by__in=ids, attachment__message__session__owner=F("made_by")
    ).values_list("made_by_id", "made_at"):
        facts[user].saw("took_it", made)
        facts[user].acts.append((made, made))
    for user, opened in CardPage.objects.filter(user__in=ids).values_list("user_id", "opened_at"):
        facts[user].saw("card_tapped", opened)
        facts[user].acts.append((opened, opened))
    for user, saved, paid in Card.objects.filter(user__in=ids).values_list(
        "user_id", "saved_at", "paid_at"
    ):
        facts[user].saw("card_saved", saved)
        facts[user].saw("paid", paid)
    for user, asked in MoreAdsAsk.objects.filter(user__in=ids).values_list("user_id", "asked_at"):
        facts[user].acts.append((asked, asked))
    invited = set(
        Invite.objects.filter(
            used_at__isnull=False, email__in=[u.username for u in listed]
        ).values_list("email", flat=True)
    )
    joined_by = dict(
        User.objects.filter(pk__in=ids, sign_up__isnull=False).values_list(
            "pk", "sign_up__link__one_use"
        )
    )
    links = {link.account_id: link for link in shop_links().filter(account__in=ids)}
    replies = _replies(links.values())
    letters = letters_of([link.thread for link in links.values()])

    began = recorded_from()
    found = []
    for account in listed:
        mine = facts[account.pk]
        mine.saw("signed_up", account.date_joined)
        own_link = links.get(account.pk)
        if own_link:
            _saw_link(mine, own_link)
        mine.saw("came_back", _came_back(mine.first.get("ad_finished"), mine.acts))
        newest = mine.newest_visit
        how = joined_by.get(account.pk)
        found.append(
            Person(
                user=account,
                joined_by=(
                    "their own link"
                    if own_link
                    else ("one-person link" if how else "shared link")
                    if account.pk in joined_by
                    else "invite"
                    if account.username in invited
                    else None
                ),
                last_seen_at=max((end for _, end in mine.seen), default=None),
                on_now=newest is not None and is_live(newest, now),
                device=newest.device if newest else None,
                visits=mine.visits,
                days=len({start.date() for start, _ in mine.seen}),
                chats=mine.chats,
                ads_finished=len(mine.finished_ads),
                steps=_steps(mine.first, began, SHOP_LINK_STEPS if own_link else STEPS),
                shop_link=own_link,
                reply=replies.get(own_link.pk) if own_link else None,
                letter=letters.get(own_link.thread_id) if own_link else None,
            )
        )
    return found


def is_live(visit: Visit, now: datetime) -> bool:
    return visit.ended_at is None and visit.last_seen_at >= now - LIVE


def _came_back(finished: datetime | None, acts: list[tuple[datetime, datetime]]) -> datetime | None:
    """The first visit or own action that starts at least AWAY after the first finished ad
    and at least AWAY after the previous visit or own action ended."""
    if finished is None:
        return None
    ended: datetime | None = None
    for start, end in sorted(acts):
        if start >= finished + AWAY and ended is not None and start >= ended + AWAY:
            return start
        ended = end if ended is None else max(ended, end)
    return None


def _steps(
    first: dict[str, datetime], began: datetime, listed: Sequence[tuple[str, str]]
) -> list[Step]:
    steps = []
    before: datetime | None = None
    for key, label in listed:
        when = first.get(key)
        took = None
        if when is not None and before is not None and when >= before:
            took = int((when - before).total_seconds())
        start = first.get(_NEEDS_RECORDS.get(key, ""))
        known = when is not None or start is None or start >= began
        steps.append(Step(key, label, when, took, known))
        if when is not None:
            before = when
    return steps


@dataclass(frozen=True)
class _Shown:
    owner: int
    session: uuid.UUID
    at: datetime
    ad: int
    picked_at: datetime | None
    seconds: float | None


def _finished_ads_shown(owners: Q) -> list[_Shown]:
    """Every finished ad the Producer showed in the chats of `owners` (a filter on the
    chat's owner): an agent message's video whose file is a finished ad of that chat, as
    chat/ad_links.py:newest_ad_files finds them. One query."""
    made = ProducedItem.objects.filter(
        kind=ProducedItem.Kind.FINISHED_AD,
        scene__isnull=True,
        job__session=OuterRef("message__session"),
        file=OuterRef("file"),
    ).order_by("pk")
    found = (
        Attachment.objects.filter(kind=Attachment.Kind.VIDEO, message__role=Message.Role.AGENT)
        .filter(owners)
        .annotate(
            ad_number=Subquery(made.values("job__number")[:1]),
            picked_at=Subquery(made.values("job__picked_at")[:1]),
            seconds=Subquery(made.values("seconds")[:1]),
        )
        .filter(ad_number__isnull=False)
        .values_list(
            "message__session__owner_id",
            "message__session_id",
            "message__created_at",
            "ad_number",
            "picked_at",
            "seconds",
        )
    )
    return [_Shown(*one) for one in found]


def first_ads_shown(owners: Iterable[int]) -> dict[int, tuple[uuid.UUID, datetime]]:
    """Each owner's first finished ad shown in a chat: the chat and when. One query."""
    first: dict[int, tuple[uuid.UUID, datetime]] = {}
    for shown in _finished_ads_shown(Q(message__session__owner__in=list(owners))):
        if shown.owner not in first or shown.at < first[shown.owner][1]:
            first[shown.owner] = (shown.session, shown.at)
    return first


def everyone(*, now: datetime | None = None) -> dict[str, Any]:
    """GET /api/activity/: every shop with its steps, live ones first, then newest seen;
    shops that have their own link and no account yet among them, by when they last did
    something or were sent it; and the sign-ups whose email is not confirmed yet."""
    began = recorded_from()
    rows = [person.as_json() for person in people(now=now)] + not_started(began)
    oldest = datetime.min.replace(tzinfo=UTC)

    def newest(row: dict[str, Any]) -> tuple[bool, datetime]:
        sent = next((step["at"] for step in row["steps"] if step["key"] == "link_sent"), None)
        return row["on_now"], row["last_seen_at"] or sent or oldest

    rows.sort(key=newest, reverse=True)
    return {
        "recorded_from": began,
        "people": rows,
        "not_confirmed": [
            {"email": email, "at": made}
            for email, made in PendingSignUp.objects.order_by("-made_at").values_list(
                "email", "made_at"
            )
        ],
    }


# --- One person's timeline ---------------------------------------------------------------


def person_timeline(
    user: User,
    *,
    before: datetime | None = None,
    limit: int | None = DEFAULT_LIMIT,
    raw: bool = False,
) -> dict[str, Any]:
    """GET /api/activity/<id>/: the person, what they did with each video, their sittings, notes on
    what the records can't be trusted for, and their newest `limit` rows older than `before`
    (default now), oldest first; `more` says older rows exist. What belongs together is one row
    (activity/folding.py), unless `raw`."""
    person, shown, more, story = _story(user, before, limit, raw)
    chats = story.chats
    return {
        "person": person.as_json(),
        "more": more,
        "videos": [one | {"session": chat_json(chats.get(one["session"]))} for one in story.videos],
        "sittings": story.sittings,
        "notes": story.notes,
        "rows": [
            _row_json(line, gap, chats, sittings.number_at(story.spans, line.at))
            for line, gap in shown
        ],
    }


type _Gap = dict[str, Any] | None


@dataclass
class Gathered:
    """All that is known of one person in the app, before any of it is folded."""

    person: Person
    chats: dict[uuid.UUID, Session]
    # In time order.
    visits: list[Visit]
    lines: list[Line]
    # The page loads that say why they leave the screen, and those with a screen recording.
    told: set[str]
    recorded_pages: set[str]

    @property
    def live(self) -> Visit | None:
        """The visit that is open now."""
        return newest_live(self.visits)


def newest_live(visits: list[Visit]) -> Visit | None:
    now = timezone.now()
    return next((one for one in reversed(visits) if is_live(one, now)), None)


@dataclass
class _Story:
    """Everything told of one person besides the rows, over their whole history."""

    chats: dict[uuid.UUID, Session]
    spans: list[sittings.Sitting]
    videos: list[dict[str, Any]]
    sittings: list[dict[str, Any]]
    notes: list[str]


def gathered(user: User, *, person: Person | None = None, raw: bool = False) -> Gathered:
    """`person`: the account's own, when it was read already."""
    if person is None:
        (person,) = people([user])
    chats = {
        chat.pk: chat
        for chat in Session.objects.filter(owner=user).only(
            "pk", "name", "created_at", "deleted_at"
        )
    }
    visits = list(Visit.objects.filter(user=user).order_by("started_at", "pk"))
    told = _pages_that_tell(visits)
    _left_by_signing_out(user, visits)
    recorded_pages = set(
        ScreenPart.objects.filter(user=user).order_by().values_list("page", flat=True).distinct()
    )
    lines = [
        *_saved_lines(user, person, chats),
        *_visit_lines(visits, told, recorded_pages),
        *_recorded_lines(user, visits, raw=raw),
    ]
    lines.sort(key=lambda line: line.at)
    _name_lines(lines)
    if not raw:
        _presses_first(lines)
    _place_in_visits(lines, visits, recorded_pages)
    return Gathered(person, chats, visits, lines, told, recorded_pages)


def _story(
    user: User, before: datetime | None, limit: int | None, raw: bool
) -> tuple[Person, list[tuple[Line, _Gap]], bool, _Story]:
    found = gathered(user, raw=raw)
    lines, visits, told = found.lines, found.visits, found.told
    began = recorded_from()
    spans = sittings.split(lines, visits, AWAY)
    folded = folding.folded(lines, visits, told, AWAY)
    story = _Story(
        found.chats,
        spans,
        videos.told(lines),
        sittings.as_json(
            spans,
            folded,
            told=told,
            recorded_pages=found.recorded_pages,
            began=began,
            live=found.live,
        ),
        sittings.notes(lines, visits, joined=user.date_joined, began=began, away=AWAY),
    )
    on_screen = sittings.merged((one.started_at, sittings.end_of(one)) for one in visits)
    rows = _with_gaps(lines if raw else folded, on_screen, began)
    if before is not None:
        rows = [one for one in rows if one[0].at < before]
    shown = rows if limit is None else rows[-max(1, min(limit, MOST_LIMIT)) :]
    return found.person, shown, len(rows) > len(shown), story


def _pages_that_tell(visits: list[Visit]) -> set[str]:
    """The page loads that say why they leave the screen and how long the person did something
    (spec #2138); one opened before that shipped says neither."""
    return {one.page for one in visits if one.ended_how or one.active_seconds}


def _left_by_signing_out(user: User, visits: list[Visit]) -> None:
    """Signing out ends the visits of that time: their pages can't say so any more."""
    outs = list(
        Row.objects.filter(user=user, kind=Row.Kind.SIGNED_OUT).values_list("at", flat=True)
    )
    for one in visits:
        since, until = one.last_seen_at - _LATE, one.last_seen_at + _NEXT_CALL
        out = next((at for at in outs if since <= at <= until), None)
        if out and not one.ended_how:
            one.ended_how = words.SIGNED_OUT
            one.ended_at = out + timedelta(microseconds=1)


def _presses_first(lines: list[Line]) -> None:
    """A press reaches the server on its own, sometimes just after what it did: it is told
    first. The lines stay in time order."""
    pressed = [one for one in lines if one.kind == Row.Kind.CLICK and one.by == "owner"]
    times = [one.at for one in pressed]
    for done in lines:
        if done.kind not in _DONE_BY_A_PRESS or done.by != "owner":
            continue
        after = bisect_left(times, done.at)
        late = times[after] - done.at if after < len(times) else _LATE * 2
        # The press nearest to it is the one that did it.
        if late <= _LATE and not (after and done.at - times[after - 1] < late):
            pressed[after].at = times[after] = done.at - timedelta(microseconds=1)
    lines.sort(key=lambda line: line.at)


def _name_lines(lines: list[Line]) -> None:
    """An id for each line from what the app saved, the same at every ask."""
    given: dict[str, int] = defaultdict(int)
    for line in lines:
        if line.id:
            continue
        name = f"{line.kind}-{line.session or 'account'}-{line.at.timestamp():.6f}"
        given[name] += 1
        line.id = name if given[name] == 1 else f"{name}-{given[name]}"


def _place_in_visits(lines: list[Line], visits: list[Visit], recorded_pages: set[str]) -> None:
    """Which screen recording shows each line, and whether staff probably did it: by its page load,
    else by the visit it happened in."""
    by_staff = {one.page for one in visits if one.by_staff}
    going = iter(visits)
    coming = next(going, None)
    open_ones: list[Visit] = []
    for line in lines:
        while coming and coming.started_at <= line.at:
            open_ones.append(coming)
            coming = next(going, None)
        open_ones = [one for one in open_ones if sittings.end_of(one) >= line.at]
        if line.by == "visitor" or line.before_sign_in:
            continue
        pages = [line.page] if line.page else [one.page for one in reversed(open_ones)]
        line.recording = next((page for page in pages if page in recorded_pages), "")
        line.by_staff = line.by == "owner" and bool(pages) and by_staff.issuperset(pages)


def _with_gaps(
    lines: list[Line], on_screen: list[tuple[datetime, datetime]], began: datetime
) -> list[tuple[Line, _Gap]]:
    """Each line with how long after the one before it ended it came, and how much of that the
    page was on the person's screen."""
    rows: list[tuple[Line, _Gap]] = []
    reached: datetime | None = None
    for line in lines:
        gap = None
        if reached is not None:
            since = min(reached, line.at)
            gap = {
                "seconds": round((line.at - since).total_seconds()),
                "on_page_seconds": (
                    None if since < began else round(_inside(on_screen, since, line.at))
                ),
            }
        rows.append((line, gap))
        # A failure that went on for hours went on beside everything else.
        end = line.at if line.group == "problems" else line.at + line.over
        reached = end if reached is None else max(reached, end)
    return rows


def _row_json(
    line: Line, gap: _Gap, chats: dict[uuid.UUID, Session], sitting: int | None
) -> dict[str, Any]:
    return {
        "id": line.id,
        "at": line.at,
        "kind": line.kind,
        "by": line.by,
        "group": line.group,
        "label": line.told,
        "text": line.text,
        "session": chat_json(chats.get(line.session) if line.session else None),
        "sitting": sitting,
        "page": line.page or None,
        "recording": {"page": line.recording, "at": line.at} if line.recording else None,
        "warn": line.warn,
        "by_staff": line.by_staff,
        "main_step": line.main_step,
        "details": line.details,
        "gap": gap,
        "count": line.count,
        "over_seconds": round(line.over.total_seconds()) if line.folded else None,
        "folded": (
            [_row_json(one, None, chats, sitting) for one in line.folded] if line.folded else None
        ),
    }


def chat_json(chat: Session | None) -> dict[str, Any] | None:
    if chat is None:
        return None
    return {"id": str(chat.pk), "name": chat.name, "hidden": chat.deleted_at is not None}


def person_text(
    user: User, *, before: datetime | None = None, limit: int | None = None, raw: bool = False
) -> str:
    """GET /api/activity/<id>/?as=text: the same story to paste to an agent, one line per row in
    Pacific time, the videos' sentences and the notes on top."""
    _, shown, more, story = _story(user, before, limit, raw)
    said = [f"{email_of(user)} in AdForge. All times are Pacific.", ""]
    said += ["Videos:", *([one["sentence"] for one in story.videos] or ["None yet."]), ""]
    if story.notes:
        said += ["Notes:", *story.notes, ""]
    if more:
        said += ["Older rows are left out.", ""]
    number = None
    for line, _ in shown:
        now_in = sittings.number_at(story.spans, line.at)
        if now_in != number:
            number = now_in
            its = story.sittings[number - 1]
            length = duration(its["end"] - its["start"])
            said += [
                "",
                f"Sitting {number}, {pacific(its['start'])} to {pacific(its['end'])}, {length}: "
                f"{its['sentence']}",
            ]
        said.append(_text_row(line))
    return "\n".join(said) + "\n"


def _text_row(line: Line) -> str:
    text = " ".join((line.text or "").split())
    # A control's name is in the label already.
    told = f": “{text}”" if text and text not in line.label else ""
    tag = " (probably staff)" if line.by_staff else ""
    return f"{pacific(line.at)}  {line.told}{told}{tag}"


def _inside(spans: list[tuple[datetime, datetime]], start: datetime, end: datetime) -> float:
    # The spans are in order and never overlap, so those before `start` are skipped at once.
    found = 0.0
    for since, to in spans[bisect_left(spans, start, key=lambda one: one[1]) :]:
        if since >= end:
            break
        found += (min(end, to) - max(start, since)).total_seconds()
    return found


def _saved_lines(user: User, person: Person, chats: dict[uuid.UUID, Session]) -> list[Line]:
    """Rows from what the app already saves, for every chat of the person's, hidden ones
    included."""
    how = {
        "invite": " through an invite",
        "shared link": " through the shared sign-up link",
        "one-person link": " through a one-person sign-up link",
        "their own link": " by pressing Make my ad on their own link",
    }.get(person.joined_by or "", "")
    lines = [Line(user.date_joined, "signed_up", "owner", f"Made their account{how}")]
    if person.shop_link:
        lines.append(
            Line(person.shop_link.made_at, "shop_link_made", "staff", "Their own link was made")
        )
    opened_by_the_app = {
        other.opened_chat: other.name or other.link
        for other in OtherProduct.objects.filter(app_opened=True, opened_chat__in=list(chats))
    }
    for chat in chats.values():
        if (product := opened_by_the_app.get(chat.pk)) is not None:
            told = f"The app opened a new chat for another product: {product}"
            lines.append(Line(chat.created_at, "app_opened_chat", "app", told, None, chat.pk))
        else:
            lines.append(
                Line(chat.created_at, "chat_opened", "owner", "Started a chat", None, chat.pk)
            )
        if chat.deleted_at:
            lines.append(
                Line(chat.deleted_at, "chat_hidden", "owner", "Deleted the chat", None, chat.pk)
            )
    said = Message.objects.filter(session__owner=user).filter(
        Q(role=Message.Role.USER) | Q(role=Message.Role.NOTICE, level=Message.Level.PROBLEM)
    )
    for message in counted(said).order_by("seq"):
        lines += message_lines(message)
    for session, shown in PlanCard.objects.filter(session__owner=user).values_list(
        "session_id", "created_at"
    ):
        lines.append(Line(shown, "ideas_shown", "app", "Showed the Ideas card", None, session))
    for job in Job.with_dropped.filter(session__owner=user).filter(
        Q(picked_at__isnull=False) | Q(dropped_at__isnull=False)
    ):
        if job.picked_at:
            lines.append(
                Line(
                    job.picked_at,
                    "ad_picked",
                    "app",
                    f"Ad {job.number} started being made",
                    None,
                    job.session_id,
                )
            )
        if job.dropped_at:
            lines.append(
                Line(
                    job.dropped_at,
                    "ad_dropped",
                    "owner",
                    f"Dropped ad {job.number}",
                    job.dropped_words or None,
                    job.session_id,
                    {"ad": job.number},
                )
            )
    for finished in _finished_ads_shown(Q(message__session__owner=user)):
        picked = finished.picked_at
        after = f", {duration(finished.at - picked)} after it was picked" if picked else ""
        lines.append(
            Line(
                finished.at,
                "ad_finished",
                "app",
                f"Showed finished ad {finished.ad}{after}",
                None,
                finished.session,
                {"ad": finished.ad, "length": finished.seconds},
            )
        )
    for question in OwnerQuestion.objects.filter(scene__job__session__owner=user).select_related(
        "scene__job"
    ):
        job = question.scene.job
        where = f"scene {question.scene.number} of ad {job.number}"
        lines.append(
            Line(
                question.asked_at,
                "question_asked",
                "app",
                f"The agent asked about {where}",
                _cut(question.question),
                job.session_id,
            )
        )
        if question.answered_at:
            words = (question.answer or {}).get("words") if question.answer else None
            lines.append(
                Line(
                    question.answered_at,
                    "question_answered",
                    "owner",
                    f"Answered the question about {where}",
                    _cut(words) if isinstance(words, str) and words else None,
                    job.session_id,
                )
            )
    lines += _post_answer_lines(user)
    lines += _app_told_lines(user)
    for link in SharedVideo.objects.filter(attachment__message__session__owner=user).select_related(
        "attachment__message"
    ):
        if link.made_by_id is None:  # For the ready email (ready_mail.py).
            by, who = "app", "The app made"
        elif link.made_by_id == user.pk:
            by, who = "owner", "Made"
        else:
            by, who = "staff", "Staff made"
        video = video_name(link.attachment.ad, link.attachment.scene)
        which = {"ad": link.attachment.ad, "scene": link.attachment.scene}
        session = link.attachment.message.session_id
        lines.append(
            Line(
                link.made_at,
                "link_made",
                by,
                f"{who} a shared link for {video}",
                None,
                session,
                which,
            )
        )
        if link.stopped_at:
            lines.append(
                Line(
                    link.stopped_at,
                    "link_stopped",
                    by,
                    f"Stopped the shared link for {video}",
                    None,
                    session,
                )
            )
    for page in CardPage.objects.filter(user=user):
        what = "pay" if page.kind == CardPage.PAY else "save a card"
        lines.append(
            Line(
                page.opened_at,
                "card_tapped",
                "owner",
                f"Tapped the offer's button (Stripe page opened to {what})",
                None,
                page.session_id,
            )
        )
    for card in Card.objects.filter(user=user).select_related("page"):
        paid_in = card.page.session_id if card.page else None
        lines.append(Line(card.saved_at, "card_saved", "owner", "Saved a card", None, paid_in))
        if card.paid_at:
            lines.append(
                Line(card.paid_at, "paid", "app", f"Was charged ${card.price}", None, paid_in)
            )
        if card.failed_at:
            lines.append(
                Line(
                    card.failed_at,
                    "charge_failed",
                    "app",
                    "The charge failed",
                    _cut(card.failed_reason) or None,
                    paid_in,
                )
            )
        if card.removed_at:
            by_shop = card.removed_by_id == user.pk
            lines.append(
                Line(
                    card.removed_at,
                    "card_removed",
                    "owner" if by_shop else "staff",
                    "Removed its card" if by_shop else "Staff removed the card",
                    None,
                    paid_in,
                )
            )
    for ask in MoreAdsAsk.objects.filter(user=user):
        lines.append(
            Line(
                ask.asked_at, "more_ads_asked", "owner", "Asked for more ads", None, ask.session_id
            )
        )
        if ask.answered_at:
            lines.append(
                Line(ask.answered_at, "ads_added", "staff", "Staff added ads", None, ask.session_id)
            )
    return lines


def _app_told_lines(user: User) -> list[Line]:
    """What the agent wrote to them, the email that their ads are ready, and how the pointer at
    Mark a fix ended."""
    from .ready_mail import ADS_READY  # It reads this one.

    lines = [
        Line(when, "agent_said", "app", "The agent wrote", _cut(text), chat, message=pk)
        for pk, chat, when, text in Message.objects.filter(
            session__owner=user, role=Message.Role.AGENT
        )
        .exclude(text="")
        .values_list("pk", "session_id", "created_at", Substr("text", 1, TEXT_LIMIT))
    ]
    for key, at in Mailed.objects.filter(user=user, kind=ADS_READY, sent=True).values_list(
        "key", "at"
    ):
        try:
            chat_id = uuid.UUID(key.split(":")[0])
        except ValueError:
            chat_id = None
        lines.append(
            Line(at, "ready_email", "app", "Emailed them that their ads are ready", None, chat_id)
        )
    for end in FixPointerEnd.objects.filter(user=user).select_related("job"):
        ad = end.job.number
        label = (
            f"Pressed Mark a fix where the pointer showed it, on ad {ad}"
            if end.how == FixPointerEnd.How.MARKED_FIX
            else f"Closed the pointer at Mark a fix on ad {ad}"
        )
        lines.append(
            Line(
                end.ended_at, "fix_pointer_ended", "owner", label, None, end.session_id, {"ad": ad}
            )
        )
    return lines


def _post_answer_lines(user: User) -> list[Line]:
    """The owner's answers to the Post question under their first ads (ticket #1774)."""
    lines = []
    for answer in PostAnswer.objects.filter(user=user).select_related("job"):
        question = "“Would you post this ad?”"
        details = {"ad": answer.job.number}
        if answer.answer == PostAnswer.Answer.CLOSED:
            label = f"Closed {question} for ad {answer.job.number} without answering"
            lines.append(
                Line(
                    answer.answered_at,
                    "post_question_closed",
                    "owner",
                    label,
                    None,
                    answer.session_id,
                    details,
                )
            )
            continue
        picked = PostAnswer.Answer(answer.answer).label
        lines.append(
            Line(
                answer.answered_at,
                "post_answer",
                "owner",
                f"Answered {question} for ad {answer.job.number}: {picked}",
                answer.why or None,
                answer.session_id,
                details | {"answer": answer.answer},
            )
        )
    return lines


def counted(said: QuerySet[Message]) -> QuerySet[Message]:
    """Messages with what `message_lines` reads of each."""
    return said.annotate(
        files=Count("attachments", distinct=True),
        fixes=Count("marked_video__fixes", distinct=True),
    ).select_related("marked_video", "sent_by")


def message_lines(message: Any) -> list[Line]:
    """An owner's message, by staff when staff wrote it, or a problem notice; `message` comes
    from `counted`."""
    lines = _message_lines(message)
    lines[0].message = message.pk
    if staff := messages.staff_sender(message):
        for line in lines:
            line.by = "staff"
        lines[0].writer = email_of(staff)
    return lines


def _message_lines(message: Any) -> list[Line]:
    session = message.session_id
    if message.role == Message.Role.NOTICE:
        return [
            Line(
                message.created_at,
                "problem_shown",
                "app",
                "Showed a problem",
                _cut(message.text),
                session,
            )
        ]
    text = _cut(message.text) or None
    if message.answers_plan_card_id:
        line = Line(
            message.created_at,
            "idea_picked",
            "owner",
            "Picked an idea on the Ideas card",
            text,
            session,
        )
    elif hasattr(message, "marked_video"):  # False when the message marks no video.
        count = message.fixes
        label = f"Sent {count} fix{'es' if count != 1 else ''} on {message.marked_video.label}"
        line = Line(message.created_at, "fixes_sent", "owner", label, text, session)
    elif message.pasted_page:
        line = Line(
            message.created_at, "page_pasted", "owner", "Pasted their product page", None, session
        )
    else:
        files = message.files
        with_files = f" with {files} file{'s' if files != 1 else ''}" if files else ""
        line = Line(
            message.created_at, "message", "owner", f"Sent a message{with_files}", text, session
        )
    lines = [line]
    # The app has a message before the first ideas read at once by itself.
    if message.sent_now_at and not (message.send_now_cut or {}).get("by_app"):
        lines.append(
            Line(message.sent_now_at, "sent_now", "owner", "Pressed Send now", None, session)
        )
    return lines


def _visit_lines(visits: list[Visit], told: set[str], recorded_pages: set[str]) -> list[Line]:
    now = timezone.now()
    lines = []
    for one in visits:
        details: dict[str, Any] = {"device": one.device, "browser": one.browser, "width": one.width}
        if one.replay:
            details["replay"] = one.replay
        if one.page in recorded_pages:
            details["recording"] = one.page
        name = f"visit-{one.pk}"
        lines.append(
            Line(
                one.started_at,
                "visit_started",
                "owner",
                words.visit_opened(one),
                None,
                None,
                details,
                id=f"{name}-start",
                page=one.page,
            )
        )
        if not is_live(one, now):
            ended = sittings.end_of(one)
            says = one.page in told
            lines.append(
                Line(
                    ended,
                    "visit_ended",
                    "owner",
                    words.visit_ended(one.ended_how, says, ended - one.started_at),
                    details=(
                        {"how": one.ended_how, "active_seconds": one.active_seconds} if says else {}
                    ),
                    id=f"{name}-end",
                    page=one.page,
                )
            )
    return lines


def _recorded_lines(user: User, visits: list[Visit], *, raw: bool) -> list[Line]:
    """Rows from the activity app's records: what the person did, also before signing in, and what
    visitors did with the shared links of the person's chats."""
    recorded = list(
        Row.objects.filter(
            Q(user=user) | Q(kind__in=ALL_SHARED, session__owner=user) | Q(shop_link__account=user)
        ).select_related("shared_video__attachment")
    )
    viewers = staff_looks.staff_viewers()
    own = {one.viewer for one in visits if not one.by_staff}
    own |= {one.viewer for one in recorded if one.kind == Row.Kind.LINK_OPENED}
    # Another shop's own link opened in the same browser is that shop's story.
    recorded += Row.objects.filter(
        user=None, shop_link=None, viewer__in=own - {""} - viewers
    ).exclude(kind__in=ALL_SHARED)
    recorded = [
        done for done in recorded if done.user_id == user.pk or staff_looks.counts(done, viewers)
    ]
    shared = [done for done in recorded if done.kind in ALL_SHARED]
    numbers = person_numbers(shared)
    # A press has its play, which says itself whether it started.
    played = {(one.shared_video_id, one.page) for one in shared if _is_a_play(one)}
    unsent = box_steps.unsent(shared)
    lines = []
    for done in recorded:
        pressed_and_played = done.kind == Row.Kind.SHARED_PRESSED and not never_started(
            done, played
        )
        if pressed_and_played and not raw:
            continue
        visitor = done.kind in ALL_SHARED
        line = recorded_line(done, person_name(done, numbers), unsent)
        if pressed_and_played:
            line.label = line.label.removesuffix(", but it never started")
        lines.append(
            replace(
                line,
                by="visitor" if visitor else "owner",
                before_sign_in=done.user_id is None and not visitor,
            )
        )
    return lines


def _is_a_play(row: Row) -> bool:
    return row.kind == Row.Kind.SHARED_PLAY and bool(row.page)


def recorded_line(row: Row, person: str | None = None, unsent: Set[int] = frozenset()) -> Line:
    """A stored row as a line by the person themselves."""
    label, text = words.recorded_label(row, person, unsent)
    # Opening their own link says itself that it comes first.
    before = row.user_id is None and row.kind not in (*ALL_SHARED, Row.Kind.LINK_OPENED)
    return Line(
        row.at,
        row.kind,
        "owner",
        f"{words.BEFORE_SIGN_IN}{label}" if before else label,
        text,
        row.session_id,
        {key: value for key, value in row.details.items() if key != "session"},
        id=f"row-{row.pk}",
        page=row.page,
        before_sign_in=before,
    )


def link_page_rows(links: Iterable[int]) -> list[dict[str, Any]]:
    """What was done on the pages of these shops' own links, folded, oldest first: for a shop with
    no account yet, which has no timeline."""
    viewers = staff_looks.staff_viewers()
    found = Row.objects.filter(user=None, shop_link__in=list(links)).order_by("at", "pk")
    lines = [
        replace(recorded_line(row), before_sign_in=True)
        for row in found
        if staff_looks.counts(row, viewers)
    ]
    return [_row_json(line, None, {}, None) for line in folding.folded(lines, [], set(), AWAY)]


# --- People on shared links (spec #1971) ---------------------------------------------------


def person_numbers(rows: Iterable[Row]) -> dict[tuple[uuid.UUID | None, str], int]:
    """Each viewer's number in each chat: Person 1 is the viewer whose first row on any of
    the chat's shared links came first. Give every shared row of the chats to number. Rows
    with no viewer id count toward no person."""
    numbers: dict[tuple[uuid.UUID | None, str], int] = {}
    counted: dict[uuid.UUID | None, int] = defaultdict(int)
    for row in sorted((one for one in rows if one.viewer), key=lambda one: (one.at, one.pk or 0)):
        key = (row.session_id, row.viewer)
        if key not in numbers:
            counted[row.session_id] += 1
            numbers[key] = counted[row.session_id]
    return numbers


def person_name(row: Row, numbers: dict[tuple[uuid.UUID | None, str], int]) -> str | None:
    """ "Person 2" for a row with a viewer id, else None."""
    number = numbers.get((row.session_id, row.viewer)) if row.viewer else None
    return f"Person {number}" if number else None


def started(rows: Iterable[Row]) -> set[tuple[int | None, str]]:
    """The (link, page load) pairs that have a play among `rows`."""
    return {
        (row.shared_video_id, row.page)
        for row in rows
        if row.kind == Row.Kind.SHARED_PLAY and row.page and moved(row.details)
    }


def shared_and_played(row: Row) -> bool:
    """Whether this row is a play of a shared video that really started."""
    return row.kind == Row.Kind.SHARED_PLAY and moved(row.details)


def never_started(press: Row, played: set[tuple[int | None, str]]) -> bool:
    """Whether a press of a shared video's play button got no play in its page load. Read
    when shown, never stored: a play reported later makes it read as that play."""
    return (press.shared_video_id, press.page) not in played


def _cut(text: str | None) -> str:
    return (text or "")[:TEXT_LIMIT]


def email_of(user: User) -> str:
    return user.email or user.username


# --- Links -------------------------------------------------------------------------------


def links(base_url: str, *, now: datetime | None = None) -> dict[str, Any]:
    """GET /api/activity/links/: every sign-up link and invite, newest first, and every
    shared video of a chat staff may see, newest opened first, each with its opens."""
    now = now or timezone.now()
    by_link: dict[int | None, list[Row]] = defaultdict(list)
    by_invite: dict[int | None, list[Row]] = defaultdict(list)
    for one in Row.objects.filter(kind=Row.Kind.LINK_OPENED).order_by("-at"):
        if one.sign_up_link_id:
            by_link[one.sign_up_link_id].append(one)
        elif one.invite_id:
            by_invite[one.invite_id].append(one)

    sign_ups = []
    for link in SignUpLink.objects.annotate(made=Count("sign_ups")):
        young = link.made_at > now - INVITE_LIFETIME
        made: int = link.made  # type: ignore[attr-defined]
        sign_ups.append(
            _sign_up_link(
                "one-person link" if link.one_use else "shared link",
                None,
                link.made_at,
                link.turned_off_at is None and (not link.one_use or young),
                made,
                by_link[link.pk],
            )
        )
    for invite in Invite.objects.all():
        sign_ups.append(
            _sign_up_link(
                "invite",
                invite.email,
                invite.made_at,
                invite.is_open(now),
                int(invite.used_at is not None),
                by_invite[invite.pk],
            )
        )
    sign_ups.sort(key=lambda one: one["made_at"], reverse=True)

    rows = list(
        Row.objects.filter(kind__in=SHARED_KINDS, shared_video__isnull=False).order_by("-at")
    )
    viewers = staff_looks.staff_viewers()
    counted = [one for one in rows if staff_looks.counts(one, viewers)]
    numbers = person_numbers(counted)
    played = started(rows)
    seen: dict[int | None, list[Row]] = defaultdict(list)
    for one in rows:
        if one.kind == Row.Kind.SHARED_PRESSED and not never_started(one, played):
            continue
        seen[one.shared_video_id].append(one)
    answers: dict[int, list[SharedAnswer]] = defaultdict(list)
    for answer in SharedAnswer.objects.exclude(viewer__in=viewers).order_by("-answered_at", "-pk"):
        answers[answer.shared_video_id].append(answer)
    began = recorded_from()
    asked_from = recorded_from("0010_shared_asked")
    videos = [
        _shared(
            shared,
            seen[shared.pk],
            answers[shared.pk],
            base_url,
            numbers,
            viewers,
            began=began,
            asked_from=asked_from,
        )
        for shared in SharedVideo.objects.filter(
            attachment__message__session__deleted_at__isnull=True
        ).select_related("attachment__message__session__owner", "made_by")
    ]
    oldest = datetime.min.replace(tzinfo=UTC)
    videos.sort(key=lambda one: (one["last_opened_at"] or oldest, one["made_at"]), reverse=True)
    return {"sign_up_links": sign_ups, "shared_videos": videos}


def _sign_up_link(
    kind: str,
    email: str | None,
    made_at: datetime,
    working: bool,
    accounts_made: int,
    opens: list[Row],
) -> dict[str, Any]:
    return {
        "kind": kind,
        "email": email,
        "made_at": made_at,
        "working": working,
        "opens": len(opens),
        "last_opened_at": opens[0].at if opens else None,
        "accounts_made": accounts_made,
        "opened": [
            {
                "at": one.at,
                "device": one.details.get("device", ""),
                "browser": one.details.get("browser", ""),
            }
            for one in opens[:NESTED]
        ],
    }


def _viewer_steps(
    chat: uuid.UUID,
    counted: list[Row],
    answers: list[SharedAnswer],
    numbers: dict[tuple[uuid.UUID | None, str], int],
    asked_from: datetime,
) -> list[tuple[dict[str, Any], bool]]:
    """Each viewer of one link that asks its question, in their order, with the first time they
    opened it, watched to the end, saw the question and answered, and whether they saw it.
    An answer means they saw it. Before `asked_from` that was not recorded, so a viewer who
    came before it, even one who came back since, reads as not known."""
    answered = {one.viewer: one.answered_at for one in answers}
    by_viewer: dict[str, list[Row]] = defaultdict(list)
    for one in sorted(counted, key=lambda row: row.at):
        if one.viewer:
            by_viewer[one.viewer].append(one)
    found = []
    for viewer, rows in sorted(by_viewer.items(), key=lambda item: numbers[chat, item[0]]):

        def first(kind: Row.Kind, *, ended: bool = False, rows: list[Row] = rows) -> Any:
            fits = (
                one.at
                for one in rows
                if box_steps.is_a(one, kind) and (one.details.get("ended") or not ended)
            )
            return next(fits, None)

        answer = answered.get(viewer)
        saw = first(Row.Kind.SHARED_ASKED) or answer
        steps = [
            Step("opened", "Opened", first(Row.Kind.SHARED_OPENED), None, True),
            Step(
                "watched", "Watched to the end", first(Row.Kind.SHARED_PLAY, ended=True), None, True
            ),
            Step(
                "saw_question",
                "Saw the question",
                saw,
                None,
                saw is not None or rows[0].at >= asked_from,
            ),
            Step("answered", "Answered", answer, None, True),
        ]
        person = {
            "person": f"Person {numbers[chat, viewer]}",
            "steps": [step.as_json() for step in steps],
        }
        found.append((person, saw is not None))
    return found


def _shared(
    link: SharedVideo,
    seen: list[Row],
    answers: list[SharedAnswer],
    base_url: str,
    numbers: dict[tuple[uuid.UUID | None, str], int],
    viewers: set[str],
    *,
    began: datetime,
    asked_from: datetime,
) -> dict[str, Any]:
    """One shared link with its counts, which leave out staff's own rows (This was me, staff
    viewer ids), and its rows newest first, staff's own among them marked `mine`."""
    chat = link.attachment.message.session
    counted = [one for one in seen if staff_looks.counts(one, viewers)]
    unsent = box_steps.unsent(seen)
    opens = [one for one in counted if one.kind == Row.Kind.SHARED_OPENED]
    plays = [one for one in counted if shared_and_played(one)]
    # A press says itself that it never started.
    pressed = {(one.viewer, one.page) for one in seen if one.kind == Row.Kind.SHARED_PRESSED}
    listed = [
        one
        for one in seen
        if one.kind != Row.Kind.SHARED_PLAY
        or shared_and_played(one)
        or (one.viewer, one.page) not in pressed
    ]
    furthest = [float(one.details["furthest"]) for one in plays if one.details.get("furthest")]
    lengths = [float(one.details["length"]) for one in plays if one.details.get("length")]
    steps = (
        _viewer_steps(chat.pk, counted, answers, numbers, asked_from)
        if shared_question.asks(link)
        else None
    )
    return {
        "session": {"id": str(chat.pk), "name": chat.name},
        "owner_email": email_of(chat.owner) if chat.owner else "",
        "made_by_email": email_of(link.made_by) if link.made_by else "",
        "video": video_name(link.attachment.ad, link.attachment.scene).capitalize(),
        "made_at": link.made_at,
        "stopped_at": link.stopped_at,
        "link": watch_link(base_url, link),
        "opens": len(opens),
        "people": len({one.viewer for one in counted if one.viewer}),
        "plays": len(plays),
        "furthest": max(furthest, default=None),
        "length": max(lengths, default=None),
        "downloads": sum(one.kind == Row.Kind.SHARED_DOWNLOAD for one in counted),
        "last_opened_at": opens[0].at if opens else None,
        # Both only on a link that asks the question under its video.
        "saw_question": None if steps is None else sum(saw for _, saw in steps),
        "people_steps": [person for person, _ in steps or []],
        # Opens before recording began were never kept (spec #1971).
        "not_recorded_before": pacific(began) if link.made_at < began else None,
        # What viewers answered under the video (activity/shared_question.py), newest first.
        "answers": [
            {
                "id": one.pk,
                "at": one.answered_at,
                "person": f"Person {number}" if number else None,
                "answer": SharedAnswer.Answer(one.answer).label,
                "text": one.text,
            }
            for one in answers[:NESTED]
            for number in [numbers.get((chat.pk, one.viewer))]
        ],
        "seen": [
            {
                "id": one.pk,
                "at": one.at,
                "kind": one.kind,
                "mine": not staff_looks.counts(one, viewers),
                "person": person_name(one, numbers),
                "what": shared_words(one, unsent=unsent),
                "device": one.details.get("device", ""),
                "browser": one.details.get("browser", ""),
            }
            for one in listed[:NESTED]
        ],
    }
