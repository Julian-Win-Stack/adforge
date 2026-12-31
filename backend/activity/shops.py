"""Staff's Shops tab: one row per shop, whatever it did with the videos Julian sent it, what it
answered and where it is in the app; the count of shops at each step; and everything about one
shop. A shop is an email address Julian wrote to, else an account, else a link of its own with
neither, else a chat whose videos fit no one shop. Staff's own looks are left out
(activity/staff_looks.py). Every sentence on the page is made here."""

import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from accounts.models import PendingSignUp
from adforge import file_store
from chat.models import Session, SharedVideo
from chat.sharing import watch_link
from jobs.models import Job, ProducedItem, Product
from outreach import chats, drafts, sorting
from outreach.models import Draft, OutreachMessage, OutreachThread, ShopLink

from . import (
    answer_mail,
    box_steps,
    shared_question,
    staff_looks,
    story,
    stuck_alerts,
    timeline,
)
from .lines import ALL_SHARED
from .models import Row, SharedAnswer, Visit
from .words import best_play, reached_the_end, whose, why_not_played

ANSWER_CUT = 80
# What proves that a browser is another shop's too.
MADE, USED = "made that account", "used that account"
# An account this close to a visit was made in it.
_JUST_MADE = timedelta(minutes=2)
# An email thread's link in a chat's name says nothing to a reader (frontend: sessionTitle.ts).
_THREAD_LINK = re.compile(
    r"\S*(?:app\.instantly\.ai/app/unibox/|mail\.google\.com/mail/)\S*", re.IGNORECASE
)
# In the order the page shows them.
GROUPS = (
    "sent",
    "opened",
    "watched",
    "part",
    "end",
    "downloaded",
    "saw_question",
    "answered",
    "watched_no_app",
    "watched_in_app",
    "in_app",
)


@dataclass
class _Began:
    """When each thing began to be recorded: the time its migration was applied."""

    opens: datetime
    people: datetime
    question: datetime
    saw_question: datetime
    watcher: datetime

    @classmethod
    def read(cls) -> _Began:
        return cls(
            timeline.recorded_from(),
            timeline.recorded_from("0006_shared_viewers_and_staff_looks"),
            timeline.recorded_from("0007_shared_answer"),
            timeline.recorded_from("0010_shared_asked"),
            timeline.recorded_from("0011_visit_viewer"),
        )


@dataclass
class SentVideo:
    """One shared link with what people did on it, newest first."""

    link: SharedVideo
    asks: bool
    emailed_at: datetime | None = None
    last_emailed_at: datetime | None = None
    # The ids of the threads it was emailed in, and of the first and the last one.
    threads: set[int] = field(default_factory=set)
    first_thread: int | None = None
    last_thread: int | None = None
    # An email not sent holds it: writing the draft makes the link.
    in_draft: bool = False
    rows: list[Row] = field(default_factory=list)
    # Staff's own looks among them (This was me, staff viewer ids): kept for Undo only.
    mine: list[Row] = field(default_factory=list)
    answers: list[SharedAnswer] = field(default_factory=list)

    @property
    def name(self) -> str:
        video = self.link.attachment
        return timeline.video_name(video.ad, video.scene).capitalize()

    @property
    def session(self) -> Session:
        return self.link.attachment.message.session

    @property
    def opened(self) -> bool:
        return bool(self.rows or self.answers)

    @property
    def given(self) -> bool:
        """Whether a shop got it. One in no email and no draft was handed over another way."""
        return self.opened or self.emailed_at is not None or not self.in_draft

    @property
    def sent_at(self) -> datetime:
        return self.emailed_at or self.link.made_at

    def of(self, kind: Row.Kind) -> list[Row]:
        return [one for one in self.rows if box_steps.is_a(one, kind)]


@dataclass
class Shop:
    key: str
    name: str
    email: str = ""
    threads: list[OutreachThread] = field(default_factory=list)
    links: list[ShopLink] = field(default_factory=list)
    person: timeline.Person | None = None
    # Its own link's row on the old People list, when it has no account yet.
    waiting: dict[str, Any] | None = None
    videos: list[SentVideo] = field(default_factory=list)
    # Ones that count nowhere, as all that was done on them is marked as staff's: for Undo.
    marked: list[SentVideo] = field(default_factory=list)
    # Links the shop made itself: not videos we sent, so they count nowhere.
    own_videos: list[SentVideo] = field(default_factory=list)
    chats: dict[uuid.UUID, Session] = field(default_factory=dict)
    own_chats: list[Session] = field(default_factory=list)
    # Only a chat whose videos fit no one shop: the shops they fit, if any, and why it is here.
    several: bool = False
    reason: str | None = None

    @property
    def known(self) -> bool:
        return self.reason is None

    @property
    def link(self) -> ShopLink | None:
        """The shop's own link: the one its account came by, else its thread's."""
        if self.person and self.person.shop_link:
            return self.person.shop_link
        return self.links[0] if self.links else None

    def thread(self) -> OutreachThread | None:
        """The thread a video was last emailed in, else its own link's, else the newest."""
        its = {thread.pk: thread for thread in self.threads}
        emailed = [
            (one.last_emailed_at, one.last_thread)
            for one in self.videos
            if one.last_emailed_at and one.last_thread in its
        ]
        if emailed:
            return its[max(emailed)[1]]
        if self.link and self.link.thread:
            return self.link.thread
        return self.threads[-1] if self.threads else None

    @property
    def rows(self) -> list[Row]:
        return [row for one in self.videos for row in one.rows]

    @property
    def plays(self) -> list[Row]:
        return [row for one in self.videos for row in one.of(Row.Kind.SHARED_PLAY)]

    @property
    def answers(self) -> list[SharedAnswer]:
        """Newest first."""
        found = [answer for one in self.videos for answer in one.answers]
        return sorted(found, key=lambda one: (one.answered_at, one.pk), reverse=True)

    def groups(self) -> list[str]:
        plays = self.plays
        ended = any(reached_the_end(one.details) for one in plays)
        saw = any(
            one.asks and (one.answers or one.of(Row.Kind.SHARED_ASKED)) for one in self.videos
        )
        holds = {
            "sent": bool(self.videos),
            # An answer comes from an opened page, also when the open itself was not recorded.
            "opened": any(one.opened for one in self.videos),
            "watched": bool(plays),
            "part": bool(plays) and not ended,
            "end": ended,
            "downloaded": any(one.of(Row.Kind.SHARED_DOWNLOAD) for one in self.videos),
            "saw_question": saw,
            "answered": bool(self.answers),
            "watched_no_app": bool(plays) and self.known and self.person is None,
            "watched_in_app": bool(plays) and self.person is not None,
            "in_app": self.person is not None,
        }
        return [group for group in GROUPS if holds[group]]


# --- Which shops there are ------------------------------------------------------------------


class Everything:
    """Every shop with its videos and what was done with them, in a fixed number of queries."""

    def __init__(self) -> None:
        self.began = _Began.read()
        self.viewers = staff_looks.staff_viewers()
        self.shops: dict[str, Shop] = {}
        # The videos of chats that have no row, by the chat's name: no shop and no views.
        self.left_out: list[tuple[str, SentVideo]] = []
        self._threads()
        self._accounts()
        self._chats()
        self._videos()
        self._waiting()
        threads = [thread for shop in self.shops.values() for thread in shop.threads]
        self.letters = timeline.letters_of(threads)
        self._keep_listed()
        listed = [thread for shop in self.shops.values() for thread in shop.threads]
        self.replies = sorting.shown_replies(listed, no_first=True)
        gone = Draft.objects.filter(automatic=True, state=Draft.State.SENT)
        self._followed_up = dict(gone.values_list("thread_id", "sent_at"))

    def followed_up_at(self, shop: Shop) -> datetime | None:
        """When AdForge sent the shop its follow-up by itself."""
        at = (self._followed_up.get(thread.pk) for thread in shop.threads)
        return max((one for one in at if one), default=None)

    def _threads(self) -> None:
        """A shop for each email address Julian wrote to, with its own links."""
        self.thread_shop: dict[int, Shop] = {}
        self.threads: dict[int, OutreachThread] = {}
        for thread in OutreachThread.objects.select_related("mailbox").order_by("pk"):
            shop = self._at(f"shop:{thread.shop_email.lower()}", str(thread), thread.shop_email)
            shop.threads.append(thread)
            self.threads[thread.pk] = thread
            shop.name = thread.shop_name or shop.name
            self.thread_shop[thread.pk] = shop
        others = []
        self.loose: list[ShopLink] = []
        self.typed: set[int] = set()
        for link in timeline.shop_links().order_by("pk"):
            if link.account_id and link.email_typed:
                self.typed.add(link.account_id)
            theirs = self.thread_shop.get(link.thread_id or 0)
            if theirs:
                theirs.links.append(link)
                if theirs.name == theirs.email:
                    theirs.name = link.shop_name
            # An address another shop typed on its own link proves nothing.
            same = None if link.email_typed else self.shops.get(f"shop:{link.email.lower()}")
            if same and same is not theirs:
                others.append((same, link))
            if not theirs and not same:
                self.loose.append(link)
        for shop, link in others:
            shop.links.append(link)

    def _accounts(self) -> None:
        """Each shop's account: the one its own link made, else one with its email address. An
        account that is no such shop's is a shop of its own."""
        people = {person.user.pk: person for person in timeline.people()}
        by_email: dict[str, list[timeline.Person]] = defaultdict(list)
        for pk, person in people.items():
            if pk not in self.typed:
                for email in {person.user.username.lower(), person.user.email.lower()} - {""}:
                    by_email[email].append(person)
        self.account_shop: dict[int, Shop] = {}
        for shop in list(self.shops.values()):
            made = [people[one.account_id] for one in shop.links if one.account_id in people]
            found = made or by_email[shop.email.lower()]
            if not found:
                continue
            shop.person = found[0]
            pk = found[0].user.pk
            first = self.account_shop.setdefault(pk, shop)
            if first is not shop:
                # Two addresses of one account are one shop: the one its own link went to.
                thread = found[0].shop_link.thread_id if found[0].shop_link else None
                kept, other = (
                    (shop, first) if self.thread_shop.get(thread or 0) is shop else (first, shop)
                )
                self._join(kept, other)
                self.account_shop[pk] = kept
        for pk, person in people.items():
            if pk not in self.account_shop:
                email = timeline.email_of(person.user)
                own = person.shop_link
                shop = self._at(f"account:{pk}", own.shop_name if own else email, email)
                shop.person = person
                self.account_shop[pk] = shop
        for link in self.loose:
            if link.account_id not in people:
                self._at(f"link:{link.pk}", link.shop_name, link.email).links.append(link)

    def _join(self, shop: Shop, other: Shop) -> None:
        """Makes `other` part of `shop`."""
        for thread in other.threads:
            self.thread_shop[thread.pk] = shop
        shop.threads = sorted(shop.threads + other.threads, key=lambda one: one.pk)
        shop.links += [one for one in other.links if one not in shop.links]
        del self.shops[other.key]

    def _chats(self) -> None:
        """The chats staff made for each shop, and the ones in its own account."""
        self.matcher = chats.Shops()
        for session in chats.made_by_staff():
            theirs = [
                self.thread_shop[pk]
                for pk in self.matcher.of(session).threads
                if pk in self.thread_shop
            ]
            if len({shop.key for shop in theirs}) == 1:
                theirs[0].chats[session.pk] = session
        for session in Session.objects.filter(owner__in=self.account_shop).order_by("-created_at"):
            assert session.owner_id is not None
            self.account_shop[session.owner_id].own_chats.append(session)

    def _videos(self) -> None:
        """Every shared link to the shop it is for, with what was done on it."""
        outside = []
        for one in self._with_what_was_done():
            owner = one.session.owner_id
            its = self.account_shop.get(owner) if owner else None
            emailed_to = {self.thread_shop[pk].key for pk in one.threads if pk in self.thread_shop}
            if its is None or emailed_to - {its.key}:
                outside.append(one)
            elif one.link.made_by_id in (owner, None) and not one.emailed_at:
                # Made by the shop, or by the app for its ready email (ready_mail.py).
                its.own_videos.append(one)
            else:
                (its.videos if one.given else its.marked).append(one)
        whose = chats.shops_of_links([one.link for one in outside], self.matcher)
        unknown: dict[uuid.UUID, list[SentVideo]] = defaultdict(list)
        for one in outside:
            fits = {
                shop.key: shop
                for thread in whose[one.link.pk].fits
                if (shop := self.thread_shop.get(thread.pk))
            }
            if len(fits) == 1:
                (shop,) = fits.values()
                (shop.videos if one.given else shop.marked).append(one)
                shop.chats[one.session.pk] = one.session
            elif one.given or one.mine:
                unknown[one.session.pk].append(one)
        products = _products([one for found in unknown.values() for one in found])
        for pk, found in unknown.items():
            counts = any(one.opened or one.emailed_at for one in found)
            first = found[0]
            product = products.get((pk, first.link.attachment.ad or 1))
            name = answer_mail.name_without_thread(first.session, product)
            name = _THREAD_LINK.sub("", name).strip(" ·") or "A shop"
            name = f"Chat “{name}”"
            if not counts:
                self.left_out += [(name, one) for one in found]
                if not any(one.mine for one in found):
                    continue
            chat = self._at(f"chat:{pk}", name, "")
            if counts:
                chat.videos = found
            else:
                chat.marked = found
            chat.chats[pk] = first.session
            fit = [whose[one.link.pk] for one in found if whose[one.link.pk].several]
            chat.several = bool(fit)
            chat.reason = _why_no_shop(fit)

    def _with_what_was_done(self) -> list[SentVideo]:
        chat = "attachment__message__session"
        videos = {
            link.pk: SentVideo(link, shared_question.asks(link))
            for link in SharedVideo.objects.select_related(
                "made_by", f"{chat}__owner", f"{chat}__shop_chat", f"{chat}__staff_note"
            )
            .select_related(f"{chat}__product")
            # The page's words, which are long, are not needed.
            .defer(f"{chat}__product__page_text", f"{chat}__product__page_text_full")
        }
        rows = list(
            Row.objects.filter(kind__in=ALL_SHARED, shared_video__isnull=False).order_by(
                "-at", "-pk"
            )
        )
        played = timeline.started(rows)
        for row in rows:
            if row.kind == Row.Kind.SHARED_PRESSED and not timeline.never_started(row, played):
                continue
            # Its press is here already, and says that it never started.
            if row.kind == Row.Kind.SHARED_PLAY and not timeline.moved(row.details):
                continue
            one = videos.get(row.shared_video_id or 0)
            if one is None:  # Its link was made since the links were read.
                continue
            (one.rows if staff_looks.counts(row, self.viewers) else one.mine).append(row)
        for answer in SharedAnswer.objects.exclude(viewer__in=self.viewers):
            if one := videos.get(answer.shared_video_id):
                one.answers.append(answer)
        by_token = {one.link.token: one for one in videos.values()}
        for thread, text, at in (
            OutreachMessage.objects.filter(
                sender=OutreachMessage.Sender.JULIAN, text__contains="/watch/"
            )
            .order_by("at", "pk")
            .values_list("thread_id", "text", "at")
        ):
            for token in chats.watch_tokens(text):
                if sent := by_token.get(token):
                    if sent.emailed_at is None:
                        sent.emailed_at, sent.first_thread = at, thread
                    sent.last_emailed_at, sent.last_thread = at, thread
                    sent.threads.add(thread)
        for listed in Draft.objects.exclude(state=Draft.State.SENT).values_list(
            "videos", flat=True
        ):
            for token in chats.watch_tokens(" ".join(video["link"] for video in listed)):
                if waits := by_token.get(token):
                    waits.in_draft = True
        return list(videos.values())

    def _waiting(self) -> None:
        """How far each shop with no account got with its own link, once it has reached it."""
        reached = {}
        for shop in self.shops.values():
            if shop.person is None:
                link = next((one for one in shop.links if one.reached), None)
                if link:
                    reached[link.pk] = (shop, link)
        found = timeline.links_not_started([one for _, one in reached.values()], self.began.opens)
        for row in found:
            reached[row["link"]][0].waiting = row

    def _keep_listed(self) -> None:
        self.shops = {
            key: shop
            for key, shop in self.shops.items()
            if self._has_a_row(shop)
            # Only opened from a panel that stood open when its last viewer was marked.
            or any(one.mine for one in shop.marked)
        }

    def _has_a_row(self, shop: Shop) -> bool:
        lettered = any(thread.pk in self.letters for thread in shop.threads)
        return bool(shop.videos or shop.person or shop.waiting or lettered)

    @property
    def listed(self) -> list[Shop]:
        """The shops with a row: all but those with nothing left but staff's own looks."""
        return [shop for shop in self.shops.values() if self._has_a_row(shop)]

    def _at(self, key: str, name: str, email: str) -> Shop:
        return self.shops.setdefault(key, Shop(key, name, email))

    def shop_json(self, shop: Shop) -> dict[str, Any] | None:
        """The shop with its thread, as a person's `shop` on the timeline is given."""
        thread, link = shop.thread(), shop.link
        if thread is None and link is None:
            return None
        reply = self.replies.get(thread.pk) if thread else None
        letter = self.letters.get(thread.pk) if thread else None
        return timeline.shop_json(link, thread, reply, letter) | {"name": shop.name}


def _products(videos: list[SentVideo]) -> dict[tuple[uuid.UUID, int], Product]:
    ads = Job.with_dropped.filter(session__in={one.session.pk for one in videos})
    return {
        (job.session_id, job.number): job.product
        for job in ads.select_related("product").defer(
            "product__page_text", "product__page_text_full"
        )
        if job.product and job.session_id
    }


def _why_no_shop(fit: list[chats.LinkShop]) -> str:
    if not fit:
        return "No email thread found for this chat"
    names = {thread.shop_email.lower(): str(thread) for one in fit for thread in one.fits}
    did = "Sent to" if all(one.emailed for one in fit) else "Fits"
    return f"{did} {len(names)} shops: {', '.join(names.values())}"


# --- The list -------------------------------------------------------------------------------


def everything() -> dict[str, Any]:
    """GET /api/activity/shops/: a row for every shop, how many are in each group, and what
    the page says under them."""
    found = Everything()
    rows = [_row(shop, found) for shop in found.listed]
    oldest = datetime.min.replace(tzinfo=UTC)
    rows.sort(key=lambda row: (row["on_now"], row["when"] or oldest), reverse=True)
    counts = Counter(group for row in rows for group in row["groups"])
    return {
        "shops": rows,
        "counts": {group: counts[group] for group in GROUPS} | {"all": len(rows)},
        "left_out": len(found.left_out),
        "recorded_from": vars(found.began),
        "notes": _under_the_list(found),
        "not_confirmed": [
            {"email": email, "at": made}
            for email, made in PendingSignUp.objects.order_by("-made_at").values_list(
                "email", "made_at"
            )
        ],
    }


def _under_the_list(found: Everything) -> list[str]:
    began = found.began
    notes = []
    if many := len(found.left_out):
        links = "1 link" if many == 1 else f"{many} links"
        is_not = "is" if many == 1 else "are"
        notes.append(f"{links} with no shop and no views {is_not} not shown.")
    notes.append(
        f"Opens, plays and downloads are recorded from {_day(began.opens)}. "
        f"People are told apart from {_day(began.people)}. "
        f"Seeing the question is recorded from {_day(began.saw_question)}. "
        f"A watcher is matched to an app account from {_day(began.watcher)}."
    )
    return notes


def _row(shop: Shop, found: Everything) -> dict[str, Any]:
    person = shop.person
    steps = _app_steps(shop)
    return {
        "key": shop.key,
        "account": person.user.pk if person else None,
        "name": shop.name,
        "facts": _facts(shop, found),
        "reason": shop.reason,
        "groups": shop.groups(),
        "video": _video_line(shop, found.began),
        "note": _note(shop),
        "app": app_line(shop),
        "steps": steps["steps"] if steps else [],
        "stopped_at": steps["stopped_at"] if steps else None,
        "when": _when(shop, found),
        "on_now": person is not None and person.on_now,
        "shop": found.shop_json(shop),
        "search": _search(shop),
    }


def _facts(shop: Shop, found: Everything) -> list[str]:
    facts = [shop.email] if shop.email and shop.email != shop.name else []
    if not shop.videos:
        return facts
    facts.append(_count(len(shop.videos), "video"))
    emailed = [one.emailed_at for one in shop.videos if one.emailed_at]
    if emailed:
        facts.append(f"sent {_day(min(emailed))}")
    else:
        facts.append(f"link made {_day(min(one.link.made_at for one in shop.videos))}")
    if at := found.followed_up_at(shop):
        facts.append(f"automatic follow-up sent {_day(at)}")
    return facts


def _video_line(shop: Shop, began: _Began) -> dict[str, Any]:
    """How far anyone got on any of its videos: `words` in bold, then `more`."""
    line: dict[str, Any] = {"words": "", "more": [], "furthest": None, "length": None}
    if not shop.videos:
        return line | {"words": "No video sent"}
    if not any(one.opened for one in shop.videos):
        # Opens from before recording were never kept, so "not opened" would be a guess.
        old = all(one.link.made_at < began.opens for one in shop.videos)
        return line | {"words": f"No open since {_day(began.opens)}" if old else "Not opened yet"}
    line |= watched_line(shop) | {"more": watched_by(shop)}
    if any(one.of(Row.Kind.SHARED_DOWNLOAD) for one in shop.videos):
        line["more"].append("downloaded")
    if any(one.of(Row.Kind.SHARED_CARD) for one in shop.videos):
        line["more"].append("opened the card page")
    elif any(one.of(Row.Kind.SHARED_LOCKED) for one in shop.videos):
        line["more"].append("pressed Download, no card")
    return line


def watched_line(shop: Shop) -> dict[str, Any]:
    """The furthest anyone watched of any of its opened videos."""
    if plays := shop.plays:
        return how_far(plays, "Watched to the end", "Watched ")
    return {"words": "Opened, didn't press play", "furthest": None, "length": None}


def watched_by(shop: Shop) -> list[str]:
    """How many of its videos were opened, and by how many people, where either is over one."""
    said = []
    if len(shop.videos) > 1:
        opened = sum(one.opened for one in shop.videos)
        said.append(f"{opened} of {len(shop.videos)} videos")
    people = {row.viewer for row in shop.rows} | {one.viewer for one in shop.answers}
    if len(people - {""}) > 1:
        said.append(f"{len(people - {''})} people")
    return said


def how_far(plays: list[Row], to_the_end: str, before: str = "") -> dict[str, Any]:
    """The furthest play in words, and as two numbers for a bar when it stopped partway."""
    best = best_play(plays)
    if reached_the_end(best.details):
        return {"words": to_the_end, "furthest": None, "length": None}
    return {
        "words": f"{before}{timeline.played_to(best.details)}",
        "furthest": best.details.get("furthest") or 0.0,
        "length": best.details.get("length") or None,
    }


def _note(shop: Shop) -> dict[str, Any] | None:
    """The one thing worth a second line: a video that didn't work for them, else what they
    answered, else that they saw the question."""
    if trouble := trouble_with(shop.videos):
        return {"words": trouble, "warn": True}
    if shop.answers:
        newest = shop.answers[0]
        said = f"Answered: {SharedAnswer.Answer(newest.answer).label}"
        if newest.text:
            said += f" · “{stuck_alerts.cut(newest.text, ANSWER_CUT)}”"
        return {"words": said, "warn": False}
    if "saw_question" in shop.groups():
        return {"words": "Saw the question, didn't answer", "warn": False}
    return None


def trouble_with(videos: Iterable[SentVideo]) -> str:
    """The newest failed load or press that never started, with no later play of that video."""
    found = []
    for one in videos:
        # Newest first: whatever is after the first play is older than it.
        for row in one.rows:
            if row.kind == Row.Kind.SHARED_PLAY:
                break
            if row.kind in (Row.Kind.SHARED_FAILED, Row.Kind.SHARED_PRESSED):
                found.append((one, row))
                break
    if not found:
        return ""
    video, row = max(found, key=lambda pair: (pair[1].at, pair[1].pk))
    if row.kind == Row.Kind.SHARED_FAILED:
        return f"{video.name} wouldn't load for them"
    return f"Pressed play on {video.name}, but it never started"


def _app_steps(shop: Shop) -> dict[str, Any] | None:
    return shop.person.as_json() if shop.person else shop.waiting


def app_line(shop: Shop) -> dict[str, str]:
    """Where the shop is in the app: `words`, then `bold`."""
    if not shop.known:
        return {"words": "Not known", "bold": ""}
    if shop.person:
        stopped = shop.person.stopped_at
        step = next((one.label for one in shop.person.steps if one.key == stopped), "")
        return {"words": "In the app · stopped at " if step else "In the app", "bold": step}
    if shop.waiting:
        opened = shop.waiting["stopped_at"] == "link_opened"
        return {"words": "Not in the app · own link ", "bold": "opened" if opened else "sent"}
    return {"words": "Not in the app", "bold": ""}


def _when(shop: Shop, found: Everything) -> datetime | None:
    """When something last happened with the shop."""
    times = [row.at for row in shop.rows]
    times += [max(one.answered_at, one.text_sent_at or one.answered_at) for one in shop.answers]
    times += [one.last_emailed_at for one in shop.videos if one.last_emailed_at]
    times += [found.letters[one.pk].at for one in shop.threads if one.pk in found.letters]
    for link in shop.links:
        times += [at for at in (link.sent_at, link.opened_at) if at]
    if shop.person:
        times.append(shop.person.last_seen_at or shop.person.user.date_joined)
    return max(times or [one.link.made_at for one in shop.videos], default=None)


def _search(shop: Shop) -> str:
    words = [shop.name, shop.email, shop.reason or ""]
    if shop.person:
        words.append(timeline.email_of(shop.person.user))
    words += [word for thread in shop.threads for word in (thread.shop_email, thread.website)]
    words += [one.name for one in (*shop.chats.values(), *shop.own_chats)]
    return "\n".join(dict.fromkeys(one for one in words if one)).lower()


# --- One shop -------------------------------------------------------------------------------


def one(key: str, base_url: str) -> dict[str, Any] | None:
    """GET /api/activity/shops/one/?key=: everything about one shop, or None when no row has
    this key. "account:<id>" finds the shop that account is, by whatever key it is listed."""
    found = Everything()
    shop = found.shops.get(key)
    if shop is None and key.startswith("account:"):
        shop = next(
            (
                its
                for pk, its in found.account_shop.items()
                if key == f"account:{pk}" and its.key in found.shops
            ),
            None,
        )
    if shop is None:
        return None
    people = _People(shop, found.began)
    marked = [one for one in shop.marked if one.mine]
    videos = sorted([*shop.videos, *marked], key=_newest_sent_first)
    seconds = _lengths(videos)
    emailed = [one.emailed_at for one in videos if one.emailed_at]
    steps = _app_steps(shop)
    return {
        "key": shop.key,
        "account": shop.person.user.pk if shop.person else None,
        "name": shop.name,
        "email": shop.email,
        "reason": shop.reason,
        "shop": found.shop_json(shop),
        "threads": [
            timeline.shop_json(
                None, thread, found.replies.get(thread.pk), found.letters.get(thread.pk)
            )["thread"]
            for thread in shop.threads
        ],
        "ask": _ask(shop),
        "story": _story(shop, found),
        "made_chats": [_chat(one) for one in _newest_first(shop.chats.values())],
        "own_chats": [_chat(one) for one in shop.own_chats],
        "emailed_at": min(emailed, default=None),
        "follow_up_at": found.followed_up_at(shop),
        "videos": [
            _video(one, people, found.began, base_url, seconds.get(one.link.attachment.file))
            for one in videos
        ],
        "own_videos": [_own_video(one) for one in sorted(shop.own_videos, key=_newest_sent_first)],
        "person": steps,
        "no_person": None if steps else _why_no_person(shop),
        "link_page_rows": (
            [] if shop.person else timeline.link_page_rows([one.pk for one in shop.links])
        ),
        "cant_know": _cant_know(shop, people, found.began),
    }


def _story(shop: Shop, found: Everything) -> dict[str, Any]:
    """What the shop did, told first: the videos it was sent, then each time it came to the app."""
    user = shop.person.user if shop.person else None
    return {
        "videos": [
            {
                "id": video.link.pk,
                "name": video.name,
                "sent_at": video.sent_at,
                "emailed": video.emailed_at is not None,
            }
            | story.sent_video(
                video.rows, video.answers, _not_recorded(video.link.made_at, found.began)
            )
            for video in sorted(shop.videos, key=_newest_sent_first)
        ],
        "blocks": (
            story.told(timeline.gathered(user), lambda viewers: other_shops(shop, found, viewers))
            if user
            else []
        ),
    }


def other_shops(
    shop: Shop, found: Everything, viewers: set[str]
) -> dict[str, list[dict[str, Any]]]:
    """What proves that these browsers are another shop's too, by browser: it made or used that
    shop's account. Its opens of a video that shop was sent are told with it, but prove nothing
    alone: a video can be forwarded. Each with its first time."""
    viewers = viewers - found.viewers
    known: dict[tuple[str, str], dict[str, Any]] = {}

    def add(viewer: str, other: Shop, what: str, at: datetime) -> None:
        email = other.email or (timeline.email_of(other.person.user) if other.person else "")
        one = known.setdefault(
            (viewer, other.key), {"email": email or other.name, "name": other.name, "did": []}
        )
        one["did"].append({"what": what, "at": at})

    used: set[tuple[str, int]] = set()
    for visit in (
        Visit.objects.filter(viewer__in=viewers, user__in=timeline.shops(), by_staff=False)
        .exclude(user=shop.person.user if shop.person else None)
        .select_related("user")
        .order_by("started_at")
    ):
        its = found.account_shop.get(visit.user_id)
        if its is None or its is shop or (visit.viewer, visit.user_id) in used:
            continue
        used.add((visit.viewer, visit.user_id))
        joined = visit.user.date_joined
        # The page opens a moment after the account is made in it.
        made = visit.started_at - _JUST_MADE <= joined <= visit.started_at + _JUST_MADE
        what, at = (MADE, joined) if made else (USED, visit.started_at)
        add(visit.viewer, its, what, at)
    for viewer, key in known:
        other = found.shops[key]
        opens = [
            (row.at, one.name) for one in other.videos for row in one.rows if row.viewer == viewer
        ]
        if opens:
            at, name = min(opens)
            add(viewer, other, f"opened the {name} you sent that shop", at)
    by_viewer: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for (viewer, _), its_shop in known.items():
        its_shop["did"].sort(key=lambda did: did["at"])
        by_viewer[viewer].append(its_shop)
    return by_viewer


def _not_recorded(made: datetime, began: _Began) -> str | None:
    if made < began.opens:
        return f"Not recorded before {timeline.pacific(began.opens)}."
    return None


def _ask(shop: Shop) -> dict[str, Any] | None:
    """Whether staff can have an email written to the shop here, and in which thread: the one
    its row's Open thread opens. None when Julian never wrote to it by email."""
    thread = shop.thread()
    if thread is None:
        return None
    if any(drafts.said_no(one) for one in shop.threads):
        state = "said_no"
    else:
        waits = any(drafts.email_waits(one) for one in shop.threads)
        state = "waiting" if waits else "ask"
    return {"state": state, "thread": thread.pk}


def _newest_sent_first(video: SentVideo) -> tuple[float, int, int, int]:
    """Videos sent in one email, or whose links were made together, go in their ads' order."""
    shown = video.link.attachment
    minute = video.sent_at.timestamp() // 60
    return -minute, shown.ad or 0, shown.scene or 0, video.link.pk


def _newest_first(sessions: Iterable[Session]) -> list[Session]:
    return sorted(sessions, key=lambda one: (one.created_at, one.pk), reverse=True)


def _chat(session: Session) -> dict[str, Any]:
    return {
        "id": str(session.pk),
        "name": session.name,
        "hidden": session.deleted_at is not None,
    }


def _lengths(videos: list[SentVideo]) -> dict[str, float | None]:
    """The length each finished video was made at, by its file: for one nobody played."""
    files = [one.link.attachment.file for one in videos]
    return dict(ProducedItem.objects.filter(file__in=files).values_list("file", "seconds"))


def _why_no_person(shop: Shop) -> str:
    if shop.several:
        return "This video fits more than one shop, so we can't tell whose steps to show."
    if not shop.known:
        return "We don't know which shop this is, so there are no steps to show."
    return "No account and no link of their own yet."


class _People:
    """Who opened a shop's videos: each browser is a person, numbered by who came first."""

    def __init__(self, shop: Shop, began: _Began) -> None:
        self.shop, self.began = shop, began
        first: dict[str, tuple[datetime, int]] = {}
        came = [(row.viewer, row.at, row.pk) for row in shop.rows]
        came += [(one.viewer, one.answered_at, one.pk) for one in shop.answers]
        for viewer, at, pk in came:
            if viewer:
                first[viewer] = min(first.get(viewer, (at, pk)), (at, pk))
        self.number = {
            viewer: number
            for number, viewer in enumerate(sorted(first, key=lambda one: first[one]), start=1)
        }
        self._accounts: dict[str, list[Visit]] = defaultdict(list)
        # Newest first; on an account the page doesn't list (staff by now) nothing is said.
        for visit in (
            Visit.objects.filter(viewer__in=self.number, user__in=timeline.shops())
            .select_related("user")
            .order_by("-started_at")
        ):
            self._accounts[visit.viewer].append(visit)
        self._links: dict[str, list[ShopLink]] = defaultdict(list)
        for row in (
            Row.objects.filter(
                kind=Row.Kind.LINK_OPENED, viewer__in=self.number, shop_link__isnull=False
            )
            .select_related("shop_link")
            .order_by("-at")
        ):
            if row.shop_link:
                self._links[row.viewer].append(row.shop_link)

    def is_its_account(self, viewer: str) -> bool:
        account = self.shop.person.user.pk if self.shop.person else None
        return any(visit.user_id == account for visit in self._accounts[viewer])

    def who(self, viewer: str) -> dict[str, Any] | None:
        """Who the person is, as far as anything proves it: `sure`, or that nothing does."""
        visits, links = self._accounts[viewer], self._links[viewer]
        if visits:
            theirs = self.is_its_account(viewer)
            person = self.shop.person
            user = person.user if theirs and person else visits[0].user
            words = f"is {timeline.email_of(user)} in the app"
            # On a chat whose shop isn't known, theirs may be one of the shops it went to.
            if self.shop.known and not theirs:
                words += ", another shop's account"
            return {"words": words, "sure": True}
        if links:
            its = {one.pk for one in self.shop.links}
            name = next((self.shop.name for one in links if one.pk in its), links[0].shop_name)
            return {"words": f"opened {whose(name)} own link", "sure": True}
        if self.number[viewer] > 1:
            words = "can't tell who: a second device, or someone it was forwarded to"
            return {"words": words, "sure": False}
        return None


def _video(
    video: SentVideo, people: _People, began: _Began, base_url: str, seconds: float | None
) -> dict[str, Any]:
    link, file = video.link, video.link.attachment.file
    lengths = [row.details["length"] for row in video.rows if row.details.get("length")]
    viewers = {row.viewer for row in video.rows} | {one.viewer for one in video.answers}
    known = sorted(viewers - {""}, key=lambda one: people.number[one])
    apart = [row for row in video.rows if not row.viewer]
    unsent = box_steps.unsent([*video.rows, *video.mine])
    return {
        "id": link.pk,
        "name": video.name,
        "length": max(lengths, default=seconds),
        "chat": _chat(video.session),
        "page": watch_link(base_url, link),
        "file": file_store.url(file) if file_store.exists(file) else None,
        "works": link.stopped_at is None and video.session.deleted_at is None,
        "emailed_at": video.emailed_at,
        "made_at": link.made_at,
        "opened": video.opened,
        "said": (
            f"{'1 person' if len(known) == 1 else f'{len(known)} people'} opened it"
            if known
            else "opened"
            if video.opened
            else "not opened yet"
        ),
        "not_recorded": _not_recorded(link.made_at, began),
        "people": [_person(viewer, video, people, unsent) for viewer in known],
        "not_told_apart": (
            {
                "words": f"Before {_day(began.people)}, people were not told apart",
                "rows": [_done(row, unsent) for row in apart],
            }
            if apart
            else None
        ),
        "mine": [_done(row, unsent) for row in video.mine],
    }


def _done(row: Row, unsent: set[int]) -> dict[str, Any]:
    return {
        "id": row.pk,
        "at": row.at,
        "what": timeline.shared_words(row, to_the_end=True, unsent=unsent),
        "device": row.details.get("device", ""),
        "browser": row.details.get("browser", ""),
    }


def _person(viewer: str, video: SentVideo, people: _People, unsent: set[int]) -> dict[str, Any]:
    rows = [row for row in video.rows if row.viewer == viewer]
    answer = next((one for one in video.answers if one.viewer == viewer), None)
    newest = rows[0].details if rows else {}
    return {
        "name": f"Person {people.number[viewer]}",
        "device": newest.get("device", ""),
        "browser": newest.get("browser", ""),
        "who": people.who(viewer),
        "steps": _person_steps(rows, answer, video.asks, people.began),
        "answer": (
            {"words": SharedAnswer.Answer(answer.answer).label, "text": answer.text}
            if answer
            else None
        ),
        "rows": [_done(row, unsent) for row in rows],
    }


def _person_steps(
    rows: list[Row], answer: SharedAnswer | None, asks: bool, began: _Began
) -> list[dict[str, Any]]:
    """The five steps of one person on one video (three where nothing is asked), and two more
    for one who was asked for a card. A step has its time `at`, or `words`; `state` is reached,
    no or unknown."""

    def step(key: str, label: str, at: datetime | None, **more: Any) -> dict[str, Any]:
        state = "reached" if at else "no"
        empty = {"words": None, "furthest": None, "length": None, "warn": False}
        return {"key": key, "label": label, "at": at, "state": state} | empty | more

    def first(kind: Row.Kind) -> datetime | None:
        return min((row.at for row in rows if box_steps.is_a(row, kind)), default=None)

    # Rows are newest first. Whoever did anything had opened it.
    came = rows[-1].at if rows else answer.answered_at if answer else None
    plays = [row for row in rows if row.kind == Row.Kind.SHARED_PLAY]
    if plays:
        watched = how_far(plays, "To the end")
        if len(plays) > 1 and any(reached_the_end(one.details) for one in plays):
            watched["words"] += f" · {len(plays)} plays"
    else:
        wrong = why_not_played(rows)
        words = timeline.shared_words(wrong) if wrong else "didn't press play"
        watched = {"words": words[0].upper() + words[1:], "warn": wrong is not None}
    steps = [
        step("opened", "Opened", first(Row.Kind.SHARED_OPENED) or came),
        step("watched", "Watched", first(Row.Kind.SHARED_PLAY), **watched),
    ]
    # Only on a link that asked for a card, so the others keep their steps.
    if locked := first(Row.Kind.SHARED_LOCKED):
        steps += [
            step("asked_for_card", "Pressed Download, no card", locked),
            step("card_page", "Opened the card page", first(Row.Kind.SHARED_CARD)),
        ]
    steps.append(step("downloaded", "Downloaded", first(Row.Kind.SHARED_DOWNLOAD)))
    if asks:
        answered = answer.answered_at if answer else None
        saw = first(Row.Kind.SHARED_ASKED) or answered
        unsure = saw is None and came is not None and came < began.saw_question
        question = step("saw_question", "Saw the question", saw)
        if unsure:
            question["state"] = "unknown"
        steps += [question, step("answered", "Answered", answered)]
    return steps


def _own_video(video: SentVideo) -> dict[str, Any]:
    plays = video.of(Row.Kind.SHARED_PLAY)
    return {
        "id": video.link.pk,
        "name": video.name,
        "made_at": video.link.made_at,
        "people": len({row.viewer for row in video.rows} - {""}),
        "plays": len(plays),
        "watched": how_far(plays, "To the end")["words"] if plays else "",
        "downloads": len(video.of(Row.Kind.SHARED_DOWNLOAD)),
    }


def _cant_know(shop: Shop, people: _People, began: _Began) -> list[str]:
    """What the records can't tell about this shop."""
    said = [
        "A person here is a browser. The same person on a phone and a laptop counts as two, and "
        "a forwarded link looks the same as a second device.",
        "“Watched 0:09” is the furthest second reached, so skipping ahead counts.",
        "Only the Download button is seen. Saving the video from the browser's own menu is not.",
    ]
    if any(one.link.made_at < began.opens for one in shop.videos):
        said.append(f"Opens before {timeline.pacific(began.opens)} were never recorded.")
    if any(
        step["state"] == "unknown"
        for one in shop.videos
        for viewer in people.number
        if any(row.viewer == viewer for row in one.rows)
        for step in _person(viewer, one, people, set())["steps"]
    ):
        said.append(
            "Whether they saw the question was not recorded before "
            f"{timeline.pacific(began.saw_question)}."
        )
    if (
        shop.person
        and people.number
        and not any(people.is_its_account(viewer) for viewer in people.number)
    ):
        said.append(
            "The shop has an account, but nothing proves the person who watched is the one who "
            "uses it."
        )
    said.append(
        "Your own looks are left out. A shop on an internet address you used in the last 30 days "
        "is left out too."
    )
    return said


def _day(when: datetime) -> str:
    """`when` as a Pacific day, like "Dec 19"."""
    return timeline.pacific(when).split(",")[0]


def _count(many: int, what: str) -> str:
    return f"{many} {what}{'' if many == 1 else 's'}"
