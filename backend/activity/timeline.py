"""Reading what a person did in the app (spec #1766, "Read API"): everyone's twelve main
steps, one person's timeline, and the sign-up and shared links with their opens.

The timeline joins two sources: what the app already saves (accounts, chats, messages,
Ideas cards, ads, shared links, card pages and cards, asks for more ads), so the past shows
from day one, and the `activity` app's own records (visits and rows) from the day it began.
Every row carries a full plain-word `label` made here, so the page and an agent read the
same words.

`people` computes steps for many accounts at once in a fixed handful of queries; other code
(the staff emails) calls it outside a request."""

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence, Set
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Count, Exists, F, OuterRef, Q, QuerySet, Subquery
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
from chat.models import Attachment, Message, Session, SharedVideo
from chat.sharing import watch_link
from jobs.models import Job, OwnerQuestion, PlanCard, ProducedItem
from outreach import sorting
from outreach.models import Mailbox, OutreachMessage, OutreachThread, ShopLink

from . import box_steps, founder_video, shared_question, staff_looks
from .models import PostAnswer, Row, ScreenPart, SharedAnswer, Visit

# A visit with no call for this long is read as ended at its last call.
LIVE = timedelta(seconds=90)
# A return: starting this long after the first finished ad and after the last visit or action.
AWAY = timedelta(minutes=30)
# Rows that are no own action for came_back: signing in is how a shop comes back.
NOT_ACTIONS = (Row.Kind.SIGNED_IN, Row.Kind.SIGNED_OUT)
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
SHARED_KINDS = (
    Row.Kind.SHARED_OPENED,
    Row.Kind.SHARED_PLAY,
    Row.Kind.SHARED_DOWNLOAD,
    Row.Kind.SHARED_PRESSED,
    Row.Kind.SHARED_FAILED,
    Row.Kind.SHARED_ASKED,
    Row.Kind.SHARED_LOCKED,
    Row.Kind.SHARED_CARD,
    Row.Kind.SHARED_OFFER,
)
PACIFIC = ZoneInfo("America/Los_Angeles")


def pacific(when: datetime) -> str:
    """`when` in Pacific time, like "Dec 18, 12:19 AM PT"."""
    local = when.astimezone(PACIFIC)
    hour = local.strftime("%I").lstrip("0")
    return f"{local:%b} {local.day}, {hour}:{local:%M %p} PT"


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
    for owner, created, sent_now in Message.objects.filter(
        session__owner__in=ids, role=Message.Role.USER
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
    for user, kind, when, what in Row.objects.filter(user__in=ids).values_list(
        "user_id", "kind", "at", "details__what"
    ):
        mine = facts[user]
        if kind not in NOT_ACTIONS:
            mine.acts.append((when, when))
        mine.seen.append((when, when))
        if kind == Row.Kind.PLAY and what == ProducedItem.Kind.FINISHED_AD:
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
                on_now=newest is not None and _live(newest, now),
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


def _live(visit: Visit, now: datetime) -> bool:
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
        )
        .filter(ad_number__isnull=False)
        .values_list(
            "message__session__owner_id",
            "message__session_id",
            "message__created_at",
            "ad_number",
            "picked_at",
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


@dataclass
class _Line:
    at: datetime
    kind: str
    by: str
    label: str
    text: str | None = None
    session: uuid.UUID | None = None
    details: dict[str, Any] = field(default_factory=dict)


def person_timeline(
    user: User, *, before: datetime | None = None, limit: int = DEFAULT_LIMIT
) -> dict[str, Any]:
    """GET /api/activity/<id>/: the person, and their newest `limit` rows older than
    `before` (default now), oldest first; `more` says older rows exist."""
    limit = max(1, min(limit, MOST_LIMIT))
    (person,) = people([user])
    chats = {
        chat.pk: chat
        for chat in Session.objects.filter(owner=user).only(
            "pk", "name", "created_at", "deleted_at"
        )
    }
    visits = list(Visit.objects.filter(user=user).order_by("started_at"))
    lines = sorted(
        _saved_lines(user, person, chats) + _recorded_lines(user, visits),
        key=lambda line: line.at,
    )
    began = recorded_from()
    on_screen = _merged([(v.started_at, v.ended_at or v.last_seen_at) for v in visits])
    rows = []
    for index, line in enumerate(lines):
        gap = None
        if index > 0:
            since = lines[index - 1].at
            gap = {
                "seconds": round((line.at - since).total_seconds()),
                "on_page_seconds": (
                    None if since < began else round(_inside(on_screen, since, line.at))
                ),
            }
        rows.append((line, gap))
    if before is not None:
        rows = [one for one in rows if one[0].at < before]
    shown = rows[-limit:]
    return {
        "person": person.as_json(),
        "more": len(rows) > len(shown),
        "rows": [_row_json(line, gap, chats) for line, gap in shown],
    }


def _row_json(
    line: _Line, gap: dict[str, Any] | None, chats: dict[uuid.UUID, Session]
) -> dict[str, Any]:
    chat = chats.get(line.session) if line.session else None
    return {
        "at": line.at,
        "kind": line.kind,
        "by": line.by,
        "label": line.label,
        "text": line.text,
        "session": (
            {"id": str(chat.pk), "name": chat.name, "hidden": chat.deleted_at is not None}
            if chat
            else None
        ),
        "details": line.details,
        "gap": gap,
    }


def _merged(spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """The times the page was on screen, with overlapping visits (two tabs) joined."""
    joined: list[tuple[datetime, datetime]] = []
    for start, end in sorted(spans):
        if joined and start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    return joined


def _inside(spans: list[tuple[datetime, datetime]], start: datetime, end: datetime) -> float:
    return sum(max((min(end, to) - max(start, since)).total_seconds(), 0.0) for since, to in spans)


def _saved_lines(user: User, person: Person, chats: dict[uuid.UUID, Session]) -> list[_Line]:
    """Rows from what the app already saves, for every chat of the person's, hidden ones
    included."""
    how = {
        "invite": " through an invite",
        "shared link": " through the shared sign-up link",
        "one-person link": " through a one-person sign-up link",
        "their own link": " by pressing Make my ad on their own link",
    }.get(person.joined_by or "", "")
    lines = [_Line(user.date_joined, "signed_up", "owner", f"Made their account{how}")]
    if person.shop_link:
        lines.append(
            _Line(person.shop_link.made_at, "shop_link_made", "staff", "Their own link was made")
        )
    for chat in chats.values():
        lines.append(
            _Line(chat.created_at, "chat_opened", "owner", "Started a chat", None, chat.pk)
        )
        if chat.deleted_at:
            lines.append(
                _Line(chat.deleted_at, "chat_hidden", "owner", "Deleted the chat", None, chat.pk)
            )
    said = (
        Message.objects.filter(session__owner=user)
        .filter(
            Q(role=Message.Role.USER) | Q(role=Message.Role.NOTICE, level=Message.Level.PROBLEM)
        )
        .annotate(
            files=Count("attachments", distinct=True),
            fixes=Count("marked_video__fixes", distinct=True),
        )
        .select_related("marked_video")
        .order_by("seq")
    )
    for message in said:
        lines += _message_lines(message)
    for session, shown in PlanCard.objects.filter(session__owner=user).values_list(
        "session_id", "created_at"
    ):
        lines.append(_Line(shown, "ideas_shown", "app", "Showed the Ideas card", None, session))
    for job in Job.with_dropped.filter(session__owner=user).filter(
        Q(picked_at__isnull=False) | Q(dropped_at__isnull=False)
    ):
        if job.picked_at:
            lines.append(
                _Line(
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
                _Line(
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
            _Line(
                finished.at,
                "ad_finished",
                "app",
                f"Showed finished ad {finished.ad}{after}",
                None,
                finished.session,
                {"ad": finished.ad},
            )
        )
    for question in OwnerQuestion.objects.filter(scene__job__session__owner=user).select_related(
        "scene__job"
    ):
        job = question.scene.job
        where = f"scene {question.scene.number} of ad {job.number}"
        lines.append(
            _Line(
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
                _Line(
                    question.answered_at,
                    "question_answered",
                    "owner",
                    f"Answered the question about {where}",
                    _cut(words) if isinstance(words, str) and words else None,
                    job.session_id,
                )
            )
    lines += _post_answer_lines(user)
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
        session = link.attachment.message.session_id
        lines.append(
            _Line(link.made_at, "link_made", by, f"{who} a shared link for {video}", None, session)
        )
        if link.stopped_at:
            lines.append(
                _Line(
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
            _Line(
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
        lines.append(_Line(card.saved_at, "card_saved", "owner", "Saved a card", None, paid_in))
        if card.paid_at:
            lines.append(
                _Line(card.paid_at, "paid", "app", f"Was charged ${card.price}", None, paid_in)
            )
        if card.failed_at:
            lines.append(
                _Line(
                    card.failed_at,
                    "charge_failed",
                    "app",
                    "The charge failed",
                    _cut(card.failed_reason) or None,
                    paid_in,
                )
            )
        if card.removed_at:
            lines.append(
                _Line(
                    card.removed_at,
                    "card_removed",
                    "staff",
                    "Staff removed the card",
                    None,
                    paid_in,
                )
            )
    for ask in MoreAdsAsk.objects.filter(user=user):
        lines.append(
            _Line(
                ask.asked_at, "more_ads_asked", "owner", "Asked for more ads", None, ask.session_id
            )
        )
        if ask.answered_at:
            lines.append(
                _Line(
                    ask.answered_at, "ads_added", "staff", "Staff added ads", None, ask.session_id
                )
            )
    return lines


def _post_answer_lines(user: User) -> list[_Line]:
    """The owner's answers to the Post question under their first ads (ticket #1774)."""
    lines = []
    for answer in PostAnswer.objects.filter(user=user).select_related("job"):
        question = "“Would you post this ad?”"
        details = {"ad": answer.job.number}
        if answer.answer == PostAnswer.Answer.CLOSED:
            label = f"Closed {question} for ad {answer.job.number} without answering"
            lines.append(
                _Line(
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
            _Line(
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


def _message_lines(message: Any) -> list[_Line]:
    """An owner's message, or a problem notice; `message` carries the `files` and `fixes`
    it was counted with."""
    session = message.session_id
    if message.role == Message.Role.NOTICE:
        return [
            _Line(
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
        line = _Line(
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
        line = _Line(message.created_at, "fixes_sent", "owner", label, text, session)
    elif message.pasted_page:
        line = _Line(
            message.created_at, "page_pasted", "owner", "Pasted their product page", None, session
        )
    else:
        files = message.files
        with_files = f" with {files} file{'s' if files != 1 else ''}" if files else ""
        line = _Line(
            message.created_at, "message", "owner", f"Sent a message{with_files}", text, session
        )
    lines = [line]
    if message.sent_now_at:
        lines.append(
            _Line(message.sent_now_at, "sent_now", "owner", "Pressed Send now", None, session)
        )
    return lines


def _recorded_lines(user: User, visits: list[Visit]) -> list[_Line]:
    """Rows from the activity app's records: the person's visits and rows, and what
    visitors did with the shared links of the person's chats."""
    now = timezone.now()
    lines = []
    with_recording = set(
        ScreenPart.objects.filter(user=user).order_by().values_list("page", flat=True).distinct()
    )
    for one in visits:
        details: dict[str, Any] = {"device": one.device, "browser": one.browser, "width": one.width}
        if one.replay:
            details["replay"] = one.replay
        if one.page in with_recording:
            details["recording"] = one.page
        lines.append(
            _Line(
                one.started_at,
                "visit_started",
                "owner",
                f"Opened the app on {_a(one.device)} in {one.browser}",
                None,
                None,
                details,
            )
        )
        if not _live(one, now):
            ended = one.ended_at or one.last_seen_at
            lines.append(
                _Line(
                    ended,
                    "visit_ended",
                    "owner",
                    f"Left the app after {duration(ended - one.started_at)}",
                )
            )
    recorded = list(
        Row.objects.filter(
            Q(user=user)
            | Q(kind__in=SHARED_KINDS, session__owner=user)
            | Q(kind=Row.Kind.LINK_OPENED, shop_link__account=user)
        ).select_related("shared_video__attachment")
    )
    viewers = staff_looks.staff_viewers()
    recorded = [
        done
        for done in recorded
        if done.kind not in SHARED_KINDS or staff_looks.counts(done, viewers)
    ]
    shared = [done for done in recorded if done.kind in SHARED_KINDS]
    numbers = person_numbers(shared)
    played = started(shared)
    unsent = box_steps.unsent(shared)
    for done in recorded:
        if done.kind == Row.Kind.SHARED_PRESSED and not never_started(done, played):
            continue
        label, text = _recorded_label(done, person_name(done, numbers), unsent)
        details = {key: value for key, value in done.details.items() if key != "session"}
        by = "visitor" if done.kind in SHARED_KINDS else "owner"
        lines.append(_Line(done.at, done.kind, by, label, text, done.session_id, details))
    return lines


def row_words(row: Row) -> str:
    """What a recorded row says happened, as the Activity page words it."""
    return _recorded_label(row)[0]


def _recorded_label(
    row: Row, person: str | None = None, unsent: Set[int] = frozenset()
) -> tuple[str, str | None]:
    """The sentence a recorded row reads as, and the control's name or what was said. A
    shared link's row names `person` ("Person 2"), or "Someone". `unsent`: see `shared_words`."""
    said = row.details
    who = person or "Someone"
    name = str(said.get("name") or "")
    area = f" in {said['area']}" if said.get("area") else ""
    match row.kind:
        case Row.Kind.SIGNED_IN:
            return "Signed in", None
        case Row.Kind.SIGNED_OUT:
            return "Signed out", None
        case Row.Kind.LINK_OPENED if row.shop_link_id:
            on = f" on {_a(said['device'])} in {said.get('browser')}" if said.get("device") else ""
            return f"Opened their own link{on}", None
        case Row.Kind.CHAT_SHOWN:
            return "Opened the chat", None
        case Row.Kind.CLICK if said.get("control") is False:
            pressed = f"“{name}”" if name else "an empty spot"
            return f"Tapped {pressed}{area} (not a button)", name or None
        case Row.Kind.CLICK:
            return f"Pressed “{name}”{area}", name or None
        case Row.Kind.TYPING:
            return f"Started typing in “{name}”{area}", name or None
        case Row.Kind.FAILED_CALL:
            what = _call_words(str(said.get("method", "")), str(said.get("path", "")))
            told = said.get("said") or None
            if not said.get("status"):
                return f"The app got no answer to {what}", told
            ending = f": “{told}”" if told else ""
            return f"The app answered {said['status']} to {what}{ending}", told
        case Row.Kind.PLAY:
            return f"Played {_recorded_video(said)} to {played_to(said)}", None
        case Row.Kind.DOWNLOAD:
            return f"Downloaded {_recorded_video(said)}", name or None
        case Row.Kind.VIDEO_FAILED:
            return f"{_recorded_video(said).capitalize()} wouldn't load", None
        case Row.Kind.OUT_OF_ADS_SHOWN:
            return "Saw the out-of-ads box", None
        case Row.Kind.OFFER_SEEN:
            where = {
                "stop": " in the out-of-ads stop",
                "meter": " in the usage meter",
                "download": " after pressing Download",
                founder_video.PAY_LINK: " on the pay link's page",
            }.get(str(said.get("where")), "")
            return f"Saw the founding offer{where}{founder_video.words(said)}", None
        case Row.Kind.SHARED_OPENED:
            on = f" on {_a(said['device'])} in {said.get('browser')}" if said.get("device") else ""
            return f"{who} opened the shared link to {_shared_video(row)}{on}", None
        case Row.Kind.SHARED_PLAY:
            return f"{who} played the shared {_shared_video(row)} to {played_to(said)}", None
        case Row.Kind.SHARED_DOWNLOAD:
            return f"{who} downloaded the shared {_shared_video(row)}", None
        case Row.Kind.SHARED_PRESSED:
            return (
                f"{who} pressed play on the shared {_shared_video(row)}, but it never started",
                None,
            )
        case Row.Kind.SHARED_FAILED:
            return f"The shared {_shared_video(row)} wouldn't load for {person or 'someone'}", None
        case Row.Kind.SHARED_ASKED if box_steps.step(row):
            return (
                f"{who} under the shared {_shared_video(row)} · {box_steps.words(row, unsent)}",
                None,
            )
        case Row.Kind.SHARED_ASKED:
            return f"{who} saw the question under the shared {_shared_video(row)}", None
        case Row.Kind.SHARED_LOCKED:
            return (
                f"{who} pressed Download on the shared {_shared_video(row)} and was asked for a"
                " card",
                None,
            )
        case Row.Kind.SHARED_CARD:
            return f"{who} opened the card page from the shared {_shared_video(row)}", None
        case Row.Kind.SHARED_OFFER:
            return (
                f"{who} saw the founding offer under the shared {_shared_video(row)}"
                f"{founder_video.words(said)}",
                None,
            )
        case _:
            return row.kind.replace("_", " ").capitalize(), None


# What a failed call was doing, in words, by its method and path.
_CALLS = (
    ("POST", re.compile(r"^/api/sessions/[^/]+/messages/$"), "sending a message"),
    ("POST", re.compile(r"^/api/sessions/$"), "starting a chat"),
    ("GET", re.compile(r"^/api/sessions/[^/]+/"), "loading the chat"),
    ("POST", re.compile(r"^/api/auth/"), "signing in"),
)


def _call_words(method: str, path: str) -> str:
    for asked, pattern, words in _CALLS:
        if method == asked and pattern.match(path):
            return words
    return f"{method} {path}".strip() or "a call"


def _recorded_video(said: dict[str, Any]) -> str:
    ad, scene = said.get("ad"), said.get("scene")
    match said.get("what"):
        case ProducedItem.Kind.FINISHED_AD:
            return f"finished ad {ad}"
        case ProducedItem.Kind.CLIP:
            return f"scene {scene}'s clip of ad {ad}"
        case "own_video":
            return "their own video"
        case _:
            return "a video"


def _shared_video(row: Row) -> str:
    link = row.shared_video
    return video_name(link.attachment.ad, link.attachment.scene) if link else "a video"


def video_name(ad: int | None, scene: int | None) -> str:
    """A shared video in words: "ad 1", "scene 2 of ad 1"."""
    if ad is None:
        return "a video"
    return f"scene {scene} of ad {ad}" if scene else f"ad {ad}"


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
        if row.kind == Row.Kind.SHARED_PLAY and row.page
    }


def never_started(press: Row, played: set[tuple[int | None, str]]) -> bool:
    """Whether a press of a shared video's play button got no play in its page load. Read
    when shown, never stored: a play reported later makes it read as that play."""
    return (press.shared_video_id, press.page) not in played


def shared_words(row: Row, *, to_the_end: bool = False, unsent: Set[int] = frozenset()) -> str:
    """What happened on a shared link, as the Activity page says it: "opened", "played to 0:22 of
    0:22" (with `to_the_end`, ", to the end" when it ended), "downloaded", "pressed play, but
    it never started", "the video wouldn't load", "saw the question", "pressed Download, asked
    for a card", "opened the card page", "saw the founding offer" with what Julian's video did, or
    a step in the feedback box as `box_steps.words` says it (`unsent`: the writing rows that
    `box_steps.unsent` found)."""
    match row.kind:
        case Row.Kind.SHARED_OPENED:
            return "opened"
        case Row.Kind.SHARED_PLAY:
            ended = ", to the end" if to_the_end and row.details.get("ended") else ""
            return f"played to {played_to(row.details)}{ended}"
        case Row.Kind.SHARED_DOWNLOAD:
            return "downloaded"
        case Row.Kind.SHARED_PRESSED:
            return "pressed play, but it never started"
        case Row.Kind.SHARED_FAILED:
            return "the video wouldn't load"
        case Row.Kind.SHARED_ASKED if box_steps.step(row):
            return box_steps.words(row, unsent)
        case Row.Kind.SHARED_ASKED:
            return "saw the question"
        case Row.Kind.SHARED_LOCKED:
            return "pressed Download, asked for a card"
        case Row.Kind.SHARED_CARD:
            return "opened the card page"
        case Row.Kind.SHARED_OFFER:
            return f"saw the founding offer{founder_video.words(row.details)}"
        case _:
            return row.kind.replace("_", " ")


def played_to(said: dict[str, Any]) -> str:
    """How far a play's details say it got: "0:12 of 0:22"."""
    furthest = clock(said.get("furthest") or 0.0)
    length = said.get("length")
    return f"{furthest} of {clock(length)}" if length else furthest


def clock(seconds: float) -> str:
    """0:12, 1:05: how a video's place is said."""
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def duration(length: timedelta) -> str:
    """12 min 4 s, 3 h 12 min, 2 d 5 h."""
    seconds = max(int(length.total_seconds()), 0)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h" if hours else f"{days} d"
    if hours:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    if minutes:
        return f"{minutes} min {seconds} s" if seconds else f"{minutes} min"
    return f"{seconds} s"


def _a(device: str) -> str:
    return f"a {device}" if device else "a device"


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
    plays = [one for one in counted if one.kind == Row.Kind.SHARED_PLAY]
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
            for one in seen[:NESTED]
        ],
    }
