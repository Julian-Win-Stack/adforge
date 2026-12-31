"""A shop's sittings: each stretch it used the app with no 30 minutes away in between, in numbers
and one sentence; and what can't be trusted about its records (spec #2138, "Reading")."""

from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import words
from .lines import GROUPS, Line
from .models import Row, Visit

type Span = tuple[datetime, datetime]

# A page's first call can come this long after what the server saved from it.
_FIRST_CALL = timedelta(minutes=2)
# What nobody can do without the app's page open in a browser.
_NEEDS_A_PAGE = {
    "message",
    "idea_picked",
    "fixes_sent",
    "page_pasted",
    "question_answered",
    "post_answer",
}


@dataclass
class Sitting:
    number: int
    start: datetime
    end: datetime
    visits: list[Visit] = field(default_factory=list)


def split(lines: list[Line], visits: list[Visit], away: timedelta) -> list[Sitting]:
    """A new sitting starts when the account had no visit and did nothing for `away`."""
    spans = [(one.started_at, end_of(one), one) for one in visits]
    acts = [(one.at, one.at, None) for one in lines if one.own_act]
    found: list[Sitting] = []
    for start, end, visit in sorted([*spans, *acts], key=lambda one: one[:2]):
        if not found or start >= found[-1].end + away:
            found.append(Sitting(len(found) + 1, start, end))
        found[-1].end = max(found[-1].end, end)
        if visit:
            found[-1].visits.append(visit)
    return found


def number_at(found: list[Sitting], when: datetime) -> int:
    """The sitting a line belongs to: the one it is in, else the last before it, else the first."""
    return max(bisect_right(found, when, key=lambda one: one.start), 1)


def as_json(
    found: list[Sitting],
    lines: list[Line],
    *,
    told: set[str],
    recorded_pages: set[str],
    began: datetime,
    live: Visit | None,
) -> list[dict[str, Any]]:
    its: dict[int, list[Line]] = {one.number: [] for one in found}
    for line in lines:
        its[number_at(found, line.at)].append(line)
    return [
        _one(one, its[one.number], told, recorded_pages, began, live in one.visits) for one in found
    ]


def _one(
    sitting: Sitting,
    lines: list[Line],
    told: set[str],
    recorded_pages: set[str],
    began: datetime,
    live: bool,
) -> dict[str, Any]:
    visits = sitting.visits
    recordings: dict[str, datetime] = {}
    for one in visits:
        if one.page in recorded_pages:
            recordings.setdefault(one.page, one.started_at)
    counts = Counter(line.group for line in lines)
    on_screen = merged([(one.started_at, end_of(one)) for one in visits])
    says = any(one.page in told for one in visits)
    return {
        "number": sitting.number,
        "start": sitting.start,
        "end": sitting.end,
        "length_seconds": round((sitting.end - sitting.start).total_seconds()),
        "on_page_seconds": (
            None
            if sitting.start < began and not visits
            else round(sum((end - start).total_seconds() for start, end in on_screen))
        ),
        "active_seconds": round(sum(one.active_seconds for one in visits)) if says else None,
        "devices": devices(visits),
        "counts": {group: counts[group] for group in GROUPS},
        "sentence": sentence([line for line in lines if line.by == "owner"], lines),
        "recordings": [{"page": page, "at": at} for page, at in recordings.items()],
        "by_staff": by_staff(visits),
        "live": live,
    }


def devices(visits: list[Visit]) -> list[str]:
    return list(dict.fromkeys(f"{one.device}, {one.browser}" for one in visits))


def by_staff(visits: list[Visit]) -> bool:
    """Whether staff probably did all of it."""
    return bool(visits) and all(one.by_staff for one in visits)


# What a sitting is told by, in the order they are said: kinds, and the words for one and more.
_SAID: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("signed_up",), "made their account", ""),
    (("message", "page_pasted"), "sent a message", "sent {} messages"),
    (("idea_picked",), "picked an idea", "picked ideas {} times"),
    (("question_answered",), "answered the agent's question", "answered {} questions"),
    (("fixes_sent",), "sent fixes", "sent fixes {} times"),
)
_SAID_LAST: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("link_made",), "made a shared link", "made {} shared links"),
    (("post_answer",), "said whether they would post the ad", "said of {} ads if they'd post them"),
    (("offer_seen", "out_of_ads_shown"), "saw the offer", "saw the offer {} times"),
    (("card_tapped",), "tapped the card button", "tapped the card button {} times"),
    (("card_saved",), "saved a card", ""),
    (("more_ads_asked",), "asked for more ads", ""),
)


def sentence(own: list[Line], lines: list[Line]) -> str:
    """What happened in a sitting, the telling things first."""
    said = did(own)
    if not said:
        pressed = sum(line.count or 1 for line in own if line.group == "presses")
        presses = "1 press" if pressed == 1 else f"{pressed} presses"
        said = [f"looked around, {presses}" if pressed else "only looked"]
    if problems := sum(line.warn for line in lines):
        said.append(words.count(problems, "problem"))
    return words.capital(", ".join(said))


def did(own: list[Line]) -> list[str]:
    """The telling things a person did, a few words each. Presses and looks are none."""
    kinds = Counter(line.kind for line in own)
    files: dict[str, Counter[str]] = {"played": Counter(), "tried": Counter(), "took": Counter()}
    clips = set()
    for line in own:
        name = words.file_name(line.details)
        if line.details.get("what") == "clip":
            clips.add(name)
        if line.kind == Row.Kind.PLAY:
            if words.moved(line.details):
                files["played"][name] += 1
            elif not line.details.get("auto"):
                files["tried"][name] += 1
        elif line.kind == Row.Kind.DOWNLOAD:
            files["took"][name] += 1
    said = _counted(kinds, _SAID)
    said += _played(files["played"], clips)
    said += [
        f"pressed play on {name} but it never started"
        for name in files["tried"]
        if name not in files["played"]
    ]
    said += [f"downloaded {name}{_more(many)}" for name, many in files["took"].items()]
    if saves := sum(words.tried_to_save(line.kind, line.details) for line in own):
        said.append(
            f"tried to save the video{f' {words.times(saves)}' if saves > 1 else ''} (blocked)"
        )
    return said + _counted(kinds, _SAID_LAST)


def _played(plays: Counter[str], clips: set[str]) -> list[str]:
    """Scene clips are told together: a shop plays several, again and again."""
    its = [name for name in plays if name in clips]
    if len(its) < 2:
        its = []
    said = []
    if its:
        many = sum(plays[name] for name in its)
        said.append(f"played {len(its)} scene clips{_more(many) if many > len(its) else ''}")
    return said + [f"played {name}{_more(many)}" for name, many in plays.items() if name not in its]


def _counted(kinds: Counter[str], table: Iterable[tuple[tuple[str, ...], str, str]]) -> list[str]:
    said = []
    for names, one, more in table:
        many = sum(kinds[name] for name in names)
        if many:
            said.append(more.format(many) if many > 1 and more else one)
    return said


def _more(many: int) -> str:
    return f" ({words.times(many)})" if many > 1 else ""


def end_of(visit: Visit) -> datetime:
    return visit.ended_at or visit.last_seen_at


def merged(spans: Iterable[Span]) -> list[Span]:
    """The times the page was on screen, with overlapping visits (two tabs) joined."""
    joined: list[Span] = []
    for start, end in sorted(spans):
        if joined and start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    return joined


def notes(
    lines: list[Line], visits: list[Visit], *, joined: datetime, began: datetime, away: timedelta
) -> list[str]:
    """Plain sentences about what these records can't be trusted for."""
    said = []
    if joined < began:
        said.append(
            "Visits, presses and plays from before recording began, "
            f"{words.pacific(began)}, were never kept."
        )
    said += [_silent(start, end) for start, end in _silences(lines, visits, began, away)]
    staff = [one for one in visits if one.by_staff]
    if staff:
        many = "1 visit was" if len(staff) == 1 else f"{len(staff)} visits were"
        said.append(
            f"{many} probably you: from a browser or network that staff use, last on "
            f"{words.pacific(staff[-1].started_at)}."
        )
    return said


def _silent(start: datetime, end: datetime) -> str:
    """The stretch is as long as its first and last action, which are all that is known of it."""
    since, until = words.pacific(start), words.pacific(end)
    when = f"at {since}" if since == until else f"between {since} and {until}"
    return (
        f"Nothing came from their browser {when}, though they used the app then: "
        "it may block the app's records."
    )


def _silences(
    lines: list[Line], visits: list[Visit], began: datetime, away: timedelta
) -> list[Span]:
    """Stretches of what the person did in the app with no visit at that time."""
    spans = [(one.started_at - _FIRST_CALL, end_of(one) + _FIRST_CALL) for one in visits]
    on_screen = merged(spans)
    starts = [start for start, _ in on_screen]
    found: list[Span] = []
    after = -1
    for line in lines:
        if line.kind not in _NEEDS_A_PAGE or line.by != "owner" or line.at < began:
            continue
        place = bisect_right(starts, line.at) - 1
        if place >= 0 and line.at <= on_screen[place][1]:
            continue
        # A visit in between ends the stretch: the browser did send something.
        if found and place == after and line.at - found[-1][1] < away:
            found[-1] = (found[-1][0], line.at)
        else:
            found.append((line.at, line.at))
        after = place
    return found
