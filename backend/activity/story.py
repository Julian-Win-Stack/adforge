"""What a shop did, told first on its panel: who opened each video staff sent it, then each time it
came to the app, with only the rows that tell what happened. All of it is worked out when it is
read (ADR 0066); the timeline (timeline.py) keeps every tap and scroll."""

import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from chat import messages
from chat.models import Attachment, Message, Session

from . import box_steps, folding, sittings, stuck_alerts, timeline, words
from .lines import Line
from .models import Row, SharedAnswer, Visit

# A break shorter than this is still the same time they came. The timeline's sittings keep their
# own 30 minutes.
AWAY = timedelta(minutes=10)
LONG_AWAY = timedelta(minutes=1)
# With nothing done, the app on their screen for less than this is a quick look.
_LOOKED = timedelta(seconds=30)
# Longer words are cut, and all of them come beside the cut ones.
CUT = 200
# The chat that opens this soon after they came is the one they came to.
_COMING_IN = timedelta(minutes=1)
# What a press did, when the app keeps it as a row of its own, is this close to it.
_SOON = timedelta(seconds=5)
_AT_THE_END = timedelta(seconds=1)
# The id of the row that says how a block ended.
_END = "end"
# What the id of a row that says they were away ends with.
_AWAY = "-away"
# What a press of New chat gets at its end once nothing was sent after it.
_UNSENT = ", sent nothing in it"

_CAME = {"link_opened", "signed_in", "visit_started"}
_WRITTEN = {"message", "idea_picked", "fixes_sent", "page_pasted"}
# These read as the timeline says them.
_AS_ON_THE_TIMELINE = {
    "signed_up",
    "password_set",
    "reset_asked",
    "chat_hidden",
    "ad_dropped",
    "sent_now",
    "ideas_shown",
    "ad_finished",
    "ready_email",
    "offer_seen",
    "out_of_ads_shown",
    "card_tapped",
    "card_saved",
    "paid",
    "charge_failed",
    "more_ads_asked",
    "download",
    "download_stopped",
    "link_made",
    "link_stopped",
    "post_answer",
    "post_question_closed",
}
_PROBLEMS = {
    "failed_call",
    "app_error",
    "slow_call",
    "offline",
    "video_failed",
    "sign_in_failed",
}
# The groups of lines (lines.py) that are things a person does. Coming, going and looking are not.
_THINGS = {"videos", "presses", "typing", "messages", "money"}
_ACCOUNT = {"signed_up", "password_set"}
# Where a press is on the offer or its card box.
_OFFER_AREAS = {"Offer box", "Julian's video", "Pay done"}
_DONE_BY_THE_OFFER = {"card_tapped", "more_ads_asked"}


@dataclass(frozen=True)
class Said:
    """A chat message as the story tells it: all its words, and the files it came with."""

    text: str
    photos: int = 0
    videos: int = 0
    # The email of the staff account that wrote it in the shop's chat.
    staff: str = ""

    @property
    def files(self) -> str:
        many = ((self.photos, "photo"), (self.videos, "video"))
        return " and ".join(words.count(number, what) for number, what in many if number)


@dataclass
class _Told:
    """One row of the story: `what` happened, the words `said` with it, and what comes `after`
    them. `who` is shop, agent, app or staff."""

    id: str
    at: datetime
    who: str
    what: str
    said: str = ""
    after: str = ""
    chat: uuid.UUID | None = None
    warn: bool = False
    # Whether it says how they came.
    came: bool = False

    @property
    def _whole(self) -> str:
        return self.said.replace("**", "").strip()

    def in_a_line(self, chats: Mapping[uuid.UUID, Session]) -> str:
        chat = chats.get(self.chat) if self.chat else None
        words_said = f": “{stuck_alerts.cut(self._whole, CUT)}”" if self._whole else ""
        after = f" {self.after}" if self.after else ""
        return f"{self.what}{words_said}{after}{f' “{chat.name}”' if chat and chat.name else ''}"

    def as_json(self, chats: Mapping[uuid.UUID, Session]) -> dict[str, Any]:
        whole = self._whole
        said = stuck_alerts.cut(whole, CUT) if whole else ""
        return {
            "id": self.id,
            "at": self.at,
            "who": self.who,
            "what": self.what,
            "said": said,
            "whole": whole if len(whole) > CUT else None,
            "after": self.after,
            "chat": timeline.chat_json(chats.get(self.chat) if self.chat else None),
            "warn": self.warn,
        }


# --- Each time they came to the app ---------------------------------------------------------


def told(
    found: timeline.Gathered, also: Callable[[set[str]], dict[str, list[dict[str, Any]]]]
) -> list[dict[str, Any]]:
    """Each time this person came to the app, newest first. `also` gives what is known of these
    browsers (viewer ids) with another shop."""
    viewers = {one.viewer for one in found.visits if one.viewer and not one.by_staff}
    return blocks(
        found.lines,
        found.visits,
        chats=found.chats,
        said=_said(found.lines),
        pages_that_tell=found.told,
        live=found.live,
        also=also(viewers) if viewers else {},
    )


def _said(lines: Iterable[Line]) -> dict[int, Said]:
    """All the words of the chat messages among `lines`, which carry only their start."""
    ids = [one.message for one in lines if one.message]
    files: dict[int, list[str]] = defaultdict(list)
    for message, kind in Attachment.objects.filter(message__in=ids).values_list(
        "message_id", "kind"
    ):
        files[message].append(kind)
    return {
        one.pk: Said(
            one.text,
            files[one.pk].count(Attachment.Kind.PICTURE),
            files[one.pk].count(Attachment.Kind.VIDEO),
            timeline.email_of(staff) if (staff := messages.staff_sender(one)) else "",
        )
        for one in Message.objects.filter(pk__in=ids)
        .select_related("sent_by")
        .only("text", "sent_by__email", "sent_by__username", "sent_by__is_staff")
    }


def blocks(
    lines: list[Line],
    visits: list[Visit],
    *,
    chats: Mapping[uuid.UUID, Session] | None = None,
    said: Mapping[int, Said] | None = None,
    pages_that_tell: set[str] | None = None,
    live: Visit | None = None,
    also: Mapping[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """`lines` and `visits` in time order, as the times they came to the app, newest first."""
    chats, also = chats or {}, also or {}
    found = []
    before: Time | None = None
    for one in times(lines, visits, pages_that_tell=pages_that_tell, live=live):
        found.append(
            {
                "start": one.start,
                "end": one.end,
                "length_seconds": round((one.end - one.start).total_seconds()),
                "away_seconds": (
                    round((one.start - before.end).total_seconds()) if before else None
                ),
                "devices": sittings.devices(one.span.visits),
                "sentence": one.sentence,
                "by_staff": one.by_staff,
                "real": one.real,
                "live": one.live is not None,
                "also": also_of(one.browsers, also),
                "rows": [row.as_json(chats) for row in one.rows(said or {})],
            }
        )
        before = one
    return found[::-1]


@dataclass
class Time:
    """One time they came to the app. In the app and the emails about visits read it as an open
    shop's story does."""

    span: sittings.Sitting
    # What the story reads: folded, in time order.
    lines: list[Line]
    pages_that_tell: set[str]
    # The visit that is open now.
    live: Visit | None = None

    @property
    def start(self) -> datetime:
        return self.span.start

    @property
    def end(self) -> datetime:
        return self.span.end

    @property
    def by_staff(self) -> bool:
        return sittings.by_staff(self.span.visits)

    @property
    def on_screen(self) -> timedelta | None:
        """How long the shop had the app on its screen. None when no visit of its was kept."""
        its = [(one.started_at, sittings.end_of(one)) for one in self._visits]
        spans = sittings.merged(its)
        return sum((end - start for start, end in spans), timedelta(0)) if spans else None

    @property
    def real(self) -> bool:
        """A real visit: not staff's, and the shop did something, or had the app on its screen
        for 30 seconds or more. Any other that is not staff's is a quick look: a tab that
        reloads itself, a back button."""
        if self.by_staff:
            return False
        return any(map(_a_thing_done, self.lines)) or (self.on_screen or timedelta(0)) >= _LOOKED

    @property
    def closed(self) -> bool:
        """Whether the shop closed the page or signed out, and has no other one open."""
        last = max(self._visits, key=sittings.end_of, default=None)
        return last is not None and last.ended_how in (Visit.EndedHow.CLOSED, words.SIGNED_OUT)

    def gone_since(self, now: datetime) -> datetime | None:
        """When the app left the shop's screen. None while it is on it."""
        if any(timeline.is_live(one, now) for one in self._visits):
            return None
        return max((sittings.end_of(one) for one in self._visits), default=self.end)

    @property
    def sentence(self) -> str:
        """What happened. What staff did while the shop was there too is no part of it."""
        lines = [one for one in self.lines if self.by_staff or not one.by_staff]
        return sittings.sentence([one for one in lines if one.by == "owner"], lines)

    @property
    def browsers(self) -> set[str]:
        """The viewer ids of the shop's browsers."""
        return {one.viewer for one in self._visits if one.viewer}

    @property
    def _visits(self) -> list[Visit]:
        return [one for one in self.span.visits if not one.by_staff]

    def rows(self, said: Mapping[int, Said]) -> list[_Told]:
        live = self.live is not None
        return _Block(self.span, self.lines, said, self.pages_that_tell, live).rows()


def times(
    lines: list[Line],
    visits: list[Visit],
    *,
    pages_that_tell: set[str] | None = None,
    live: Visit | None = None,
) -> list[Time]:
    """The times they came to the app, oldest first."""
    spans, told = sittings.split(lines, visits, AWAY), pages_that_tell or set()
    if not spans:
        return []
    its: dict[int, list[Line]] = defaultdict(list)
    for line in folding.folded(lines, visits, told, AWAY):
        its[sittings.number_at(spans, line.at)].append(line)
    return [
        Time(span, _theirs(its[span.number], span), told, live if live in span.visits else None)
        for span in spans
    ]


def visits(found: timeline.Gathered, *, since: datetime | None = None) -> list[Time]:
    """The times the shop itself came, oldest first: what staff did in its account is left out
    before the times are told apart, so that a look of theirs makes no visit longer. `since`: only
    what came after it, as if nothing had been before."""
    its = [one for one in found.visits if not one.by_staff]
    lines = [one for one in found.lines if not one.by_staff]
    if since:
        lines = [one for one in lines if one.at > since]
        its = [_from(one, since) for one in its if sittings.end_of(one) > since]
    live = timeline.newest_live(its)
    return times(lines, its, pages_that_tell=found.told, live=live)


def _from(visit: Visit, since: datetime) -> Visit:
    if visit.started_at >= since:
        return visit
    rest = copy(visit)
    rest.started_at = since
    return rest


def _a_thing_done(line: Line) -> bool:
    """Whether the shop did this itself, in the app. Coming, leaving, scrolling and problems of
    the app's are none, nor is a video that played by itself."""
    if line.by != "owner" or line.by_staff or line.before_sign_in:
        return False
    if line.kind == Row.Kind.PLAY:
        return not line.details.get("auto")
    return line.group in _THINGS or line.kind in _ACCOUNT


@dataclass(frozen=True)
class Thing:
    """One thing the story tells of a time they came, in one line."""

    id: str
    at: datetime
    words: str
    # The same thing keeps this when only its chat got a name, or when they left it unsent.
    same: str
    # Whether it is something that happened to the shop: not that they came or looked away for a
    # while, nor a problem of the app's, nor what staff wrote.
    news: bool
    # Shop, agent, app or staff.
    who: str
    # The words without what was said or written.
    what: str

    @property
    def away(self) -> bool:
        """Whether it says that they looked away for a while."""
        return self.id.endswith(_AWAY)


def things_told(time: Time, chats: Mapping[uuid.UUID, Session]) -> list[Thing]:
    """What the story tells of a time they came, in order, without how it ended."""
    return [
        Thing(
            one.id,
            one.at,
            one.in_a_line(chats),
            one.in_a_line({}).removesuffix(_UNSENT),
            not (
                one.came
                or one.id.endswith(_AWAY)
                or one.who == "staff"
                or (one.who == "app" and one.warn)
            ),
            one.who,
            one.what,
        )
        for one in time.rows(_said(time.lines))
        if one.id != _END
    ]


def _theirs(lines: list[Line], span: sittings.Sitting) -> list[Line]:
    """A block's lines without what staff wrote in the chat after the shop left, and what came of
    that."""
    after = next(
        (
            at
            for at, one in enumerate(lines)
            if one.by == "staff" and one.kind in _WRITTEN and one.at > span.end
        ),
        None,
    )
    return lines[:after]


def also_of(
    browsers: Iterable[str], known: Mapping[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """The other shops these browsers are `known` as."""
    return _joined(shop for one in sorted(browsers) for shop in known.get(one, []))


def _joined(shops: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The other shops two or more browsers are known as, each shop once with all that shows it."""
    names: dict[str, str] = {}
    did: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for one in shops:
        names[one["email"]] = one["name"]
        did[one["email"]] += one["did"]
    return [
        {"email": email, "name": names[email], "did": sorted(its, key=lambda one: one["at"])}
        for email, its in did.items()
    ]


@dataclass
class _Problem:
    row: _Told
    lines: list[Line] = field(default_factory=list)


class _Block:
    """Reads one block's folded lines, in time order, into the rows of its story."""

    def __init__(
        self,
        span: sittings.Sitting,
        lines: list[Line],
        said: Mapping[int, Said],
        pages_that_tell: set[str],
        live: bool,
    ) -> None:
        self.span, self.lines, self.said = span, lines, said
        self.pages_that_tell, self.live = pages_that_tell, live
        self.found: list[_Told] = []
        # Whether they are signed in, the chat they have open, and how they came to it.
        self.inside = False
        self.out: _Told | None = None
        self.chat: uuid.UUID | None = None
        self.came: _Told | None = None
        # A press of New chat that nothing was sent after yet.
        self.new_chat: _Told | None = None
        self.problems: dict[str, _Problem] = {}

    def rows(self) -> list[_Told]:
        for line in self.lines:
            if line.by == "visitor":
                continue
            if line.by == "staff":
                if line.kind in _WRITTEN:
                    self._wrote(line)
                continue
            self._read(line)
        self._nothing_sent()
        self._closed_for_long()
        for problem in self.problems.values():
            problem.row.what = f"Problem: {_problem(problem.lines)}"
        self._ended()
        return sorted(self.found, key=lambda one: one.at)

    def _add(self, line: Line, who: str, what: str, said: str = "", **more: Any) -> _Told:
        row = _Told(line.id, line.at, who, what, said, **more)
        self.found.append(row)
        return row

    def _read(self, line: Line) -> None:
        details = line.details
        if line.kind in _CAME:
            self._came(line)
        elif line.kind in _WRITTEN:
            self._wrote(line)
        elif line.kind in _PROBLEMS:
            key = _problem_kind(line)
            if key not in self.problems:
                self.problems[key] = _Problem(self._add(line, "app", "", warn=True))
            self.problems[key].lines.append(line)
        elif line.kind == Row.Kind.CLICK:
            self._pressed(line)
        elif line.kind in _AS_ON_THE_TIMELINE:
            if line.kind == "signed_up":
                self.inside = True
            who = "shop" if line.by == "owner" else "app"
            chat = line.session if line.kind == "chat_hidden" else None
            self._add(line, who, line.label, line.text or "", chat=chat, warn=line.warn)
        else:
            match line.kind:
                case Row.Kind.CHAT_SHOWN if line.session and line.session != self.chat:
                    self._opened(line)
                case "chat_opened":
                    if self.new_chat:  # It led to this.
                        self.found.remove(self.new_chat)
                        self.new_chat = None
                    self.chat = line.session
                    self._add(line, "shop", "Started the chat", chat=line.session)
                case "app_opened_chat":
                    if self.new_chat:
                        self.found.remove(self.new_chat)
                        self.new_chat = None
                    self.chat = line.session
                    self._add(line, "app", line.label)
                case "question_answered":
                    self._add(line, "shop", f"Shop {words.small(line.label)}", line.text or "")
                case "question_asked":
                    self._add(line, "agent", line.label, line.text or "")
                case "agent_said":
                    self._add(line, "agent", "Agent answered", self._words(line))
                case "problem_shown":
                    self._add(line, "app", line.label, line.text or "", warn=True)
                case Row.Kind.PLAY if words.moved(details) or not details.get("auto"):
                    brief = words.play_briefly(details) if "started" in details else line.label
                    self._add(line, "shop", brief, warn=line.warn)
                case Row.Kind.MENU_OPENED if words.tried_to_save(line.kind, details):
                    what = f"Tried to save {words.file_name(details)} (blocked)"
                    self._add(line, "shop", what)
                case "away":
                    self._away(line)
                case Row.Kind.SIGNED_OUT:
                    self.inside, self.chat = False, None
                    self.out = self._add(line, "shop", "Signed out")

    def _words(self, line: Line) -> str:
        its = self.said.get(line.message or 0)
        return its.text if its else line.text or ""

    def _came(self, line: Line) -> None:
        """How they came: signing in is part of opening their own link, and opening the app part
        of either."""
        if line.kind == Row.Kind.LINK_OPENED:
            what = f"Came in by {'their own' if 'their own' in line.label else 'a sign-up'} link"
        elif self.inside:
            return
        else:
            what = "Signed in" if line.kind == Row.Kind.SIGNED_IN else "Came to the app"
        self.inside, self.chat = True, None
        self.came = self._add(line, "shop", what, came=True)

    def _opened(self, line: Line) -> None:
        self._nothing_sent()
        self.chat = line.session
        came = self.came
        if came and self.found[-1] is came and line.at - came.at <= _COMING_IN:
            came.what, came.chat, self.came = f"{came.what}, opened the chat", line.session, None
        else:
            self._add(line, "shop", "Opened the chat", chat=line.session)

    def _nothing_sent(self) -> None:
        if self.new_chat and not self.live:
            self.new_chat.what += _UNSENT
        self.new_chat = None

    def _wrote(self, line: Line) -> None:
        its = self.said.get(line.message or 0, Said(line.text or ""))
        who = f"Staff ({its.staff})" if its.staff else "Shop"
        text, files = its.text, its.files
        if line.kind == "message":
            what = f"{who} wrote" if text else f"{who} sent {files or 'a message with no words'}"
        elif line.kind == "idea_picked":
            what = f"{who} picked an idea"
        else:
            what = f"{who} {words.small(line.label)}"
        if line.kind == "page_pasted":  # Its words are a whole page.
            text = ""
        after = f"with {files}" if files and text else ""
        self._add(line, "staff" if its.staff else "shop", what, text, after=after)

    def _pressed(self, line: Line) -> None:
        """A press is a row only when it starts or ends something the app keeps no row of."""
        said = line.details
        name = str(said.get("name") or "")
        if folding.opens_a_file(line):
            self._opened_a_file(line, name)
            return
        self._away(line)
        if said.get("control") is False:
            return
        elif name == "New chat":
            self._nothing_sent()
            self.chat = None
            self.new_chat = self._add(line, "shop", "Pressed “New chat”")
        elif name.startswith("Mark a fix"):
            self._add(line, "shop", f"Pressed “{name}”")
        elif said.get("area") in _OFFER_AREAS:
            if not any(
                one.kind in _DONE_BY_THE_OFFER and abs(one.at - line.at) <= _SOON
                for one in self.lines
            ):
                self._add(line, "shop", line.label)

    def _away(self, line: Line) -> None:
        """The long looks away a line folds, as those a press led to, are told; short ones never."""
        long = [(at, gone) for at, gone in _aways(line) if gone >= LONG_AWAY]
        if long:
            what = line.label if line.kind == "away" and not line.count else _away_for(long)
            self.found.append(_Told(f"{line.id}{_AWAY}", long[0][0], "shop", what))

    def _closed_for_long(self) -> None:
        """The page was closed and another one opened later: no page load tells of that alone."""
        until, seen = self.span.start, set[str]()
        for visit in self.span.visits:
            gone = visit.started_at - until
            if seen and visit.page not in seen and gone >= LONG_AWAY:
                what = f"Away from the app for {words.duration(gone)}"
                self.found.append(_Told(f"visit-{visit.pk}{_AWAY}", until, "shop", what))
            seen.add(visit.page)
            until = max(until, sittings.end_of(visit))

    def _opened_a_file(self, line: Line, name: str) -> None:
        # The page names it "Photo you attached (1)".
        theirs = name.startswith("Photo you attached")
        what = "Opened the photo they attached in a new tab" if theirs else line.label
        if theirs and line.folded and line.over >= LONG_AWAY:
            what += f", back after {words.duration(line.over)}"
        self._add(line, "shop", what)

    def _ended(self) -> None:
        """How the block ended, as far as it is known: with no visit, nothing says so."""
        if self.live:
            self.found.append(_Told(_END, self.span.end, "shop", "Still here"))
            return
        near = self.span.end - _AT_THE_END
        if self.out and self.out.at >= near:
            self.out.what = "Signed out and left"
            return
        if not self.span.visits:
            return
        last = max(self.span.visits, key=sittings.end_of)
        what = "Left"
        if sittings.end_of(last) >= near:
            if last.ended_how == Visit.EndedHow.CLOSED:
                what = "Left: closed the page or moved on"
            elif last.ended_how == Visit.EndedHow.HIDDEN:
                what = "Left: switched away and didn't come back"
            elif not last.ended_how and last.page in self.pages_that_tell:
                what = "Left: the page stopped answering"
        self.found.append(_Told(_END, self.span.end, "shop", what))


def _problem_kind(line: Line) -> str:
    """Problems with the same one are one row."""
    if line.kind == Row.Kind.FAILED_CALL:
        return words.failed_calls(line.details, 1, timedelta(0))
    if line.kind == Row.Kind.VIDEO_FAILED:
        return words.file_name(line.details)
    return line.kind


def _problem(lines: list[Line]) -> str:
    first = lines[0]
    said = first.details
    many = sum(int(one.count or one.details.get("times") or 1) for one in lines)
    how_often = f" {words.times(many)}" if many > 1 else ""
    match first.kind:
        case Row.Kind.FAILED_CALL:
            over = max(_until(one) for one in lines) - first.at
            return words.failed_calls(said, many, over)
        case Row.Kind.APP_ERROR:
            return f"the app hit an error{how_often}: {said.get('message') or 'no message'}"
        case Row.Kind.SLOW_CALL:
            longest = max(float(one.details.get("ms") or 0) for one in lines) / 1000
            most = "up to " if many > 1 else ""
            return f"the app was slow{how_often}, {most}{words.seconds_words(longest)}"
        case Row.Kind.OFFLINE:
            return f"they lost the internet connection{how_often}"
        case Row.Kind.VIDEO_FAILED:
            return f"{words.file_name(said)} wouldn't load{how_often}"
        case _:
            return f"signing in failed{how_often}"


def _aways(line: Line) -> list[tuple[datetime, timedelta]]:
    """Each look away a line folds: when it began and how long it was."""
    aways, left = [], None
    for one in line.folded or []:
        if one.kind == "visit_ended":
            left = one.at
        elif one.kind == "visit_started" and left:
            aways.append((left, one.at - left))
            left = None
    return aways


def _away_for(aways: list[tuple[datetime, timedelta]]) -> str:
    gone = words.duration(sum((gone for _, gone in aways), timedelta(0)))
    if len(aways) == 1:
        return f"Away from the tab for {gone}"
    return f"Away from the tab {words.times(len(aways))}, {gone} in all"


def _until(line: Line) -> datetime:
    return line.at + (line.over or words.length_of(line.details.get("seconds")))


# --- The videos staff sent ------------------------------------------------------------------


def sent_video(
    rows: list[Row], answers: list[SharedAnswer], not_recorded: str | None
) -> dict[str, Any]:
    """What was done with one video staff sent, by each browser that opened it, first come first.
    With nobody, `not_opened` says so, or that it can't be known."""
    its: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        its[row.viewer].append(row)
    answered = {one.viewer: one for one in answers}
    people = [_viewer(its.get(viewer, []), answered.get(viewer)) for viewer in {*its, *answered}]
    people.sort(key=lambda one: one["opened_at"])
    nobody = f"No open known. {not_recorded}" if not_recorded else "Not opened"
    return {"people": people, "not_opened": None if people else nobody}


def _viewer(rows: list[Row], answer: SharedAnswer | None) -> dict[str, Any]:
    def of(kind: Row.Kind) -> list[Row]:
        return [one for one in rows if box_steps.is_a(one, kind)]

    plays = [one for one in of(Row.Kind.SHARED_PLAY) if words.moved(one.details)]
    wrong = words.why_not_played(rows)
    best = words.best_play(plays).details if plays else None
    to_the_end = best is not None and words.reached_the_end(best)
    if best is not None:
        watched = f"watched to {'the end' if to_the_end else words.played_to(best)}"
    else:
        watched = words.shared_words(wrong) if wrong else "didn't press play"
    did = [f"played {words.times(len(plays))}"] if len(plays) > 1 else []
    did += _did_besides_playing(rows, answer)
    opened = of(Row.Kind.SHARED_OPENED) or rows
    times = [one.at for one in opened] or ([answer.answered_at] if answer else [])
    return {
        "opened_at": min(times),
        "device": rows[0].details.get("device", "") if rows else "",
        # From before one person was told apart from another.
        "not_told_apart": bool(rows) and not rows[0].viewer,
        "watched": watched,
        "to_the_end": to_the_end,
        "warn": best is None and wrong is not None,
        "did": did,
    }


def _did_besides_playing(rows: list[Row], answer: SharedAnswer | None) -> list[str]:
    kinds = {one.kind for one in rows}
    did = [
        said
        for kind, said in (
            (Row.Kind.SHARED_DOWNLOAD, "downloaded"),
            (Row.Kind.SHARED_LOCKED, "pressed Download and was asked for a card"),
            (Row.Kind.SHARED_CARD, "opened the card page"),
        )
        if kind in kinds
    ]
    if answer:
        label = SharedAnswer.Answer(answer.answer).label
        own = answer.answer == SharedAnswer.Answer.OWN_WORDS
        did.append(f"wrote “{answer.text}”" if own else f"answered “{label}”")
        if answer.text and not own:
            did.append(f"wrote “{answer.text}”")
    return did


def on_a_video(name: str, rows: list[Row], answer: SharedAnswer | None) -> str:
    """What one person did with one video staff sent, in a sentence. `rows` are newest first."""
    plays = [one for one in rows if one.kind == Row.Kind.SHARED_PLAY and words.moved(one.details)]
    if plays:
        best = words.best_play(plays).details
        ended = sum(words.reached_the_end(one.details) for one in plays)
        far = "the end" if ended else words.played_to(best)
        every = f" {words.times(ended)}" if ended == len(plays) > 1 else ""
        did = [f"watched {name} to {far}{every}"]
        if len(plays) > 1 and not every:
            did.append(f"played {words.times(len(plays))}")
    else:
        wrong = words.why_not_played(rows)
        did = [f"opened {name}", *([words.shared_words(wrong)] if wrong else [])]
    return words.capital(", ".join(did + _did_besides_playing(rows, answer)))
