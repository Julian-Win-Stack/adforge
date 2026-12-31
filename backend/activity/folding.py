"""Folding a shop's timeline for a reader (spec #2138, "Folding"): several stored rows that are one
thing to a person read as one line. Only in what is returned: every stored row stays as it is,
inside the line that folds it."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from . import words
from .lines import Line, fold
from .models import Row, Visit

# A press this close before what it did belongs to it.
JUST_BEFORE = timedelta(seconds=2)
# A play can be stamped a moment before the press that began it.
_JUST_AFTER = timedelta(seconds=0.5)
# Presses of one control further apart than this are not "again and again".
_AGAIN = timedelta(minutes=2)
_SAME_SPOT = 3
# A page load looked at for less than this, with nothing done, is one line.
_GLANCE = timedelta(seconds=10)
_PLAY_NAMES = ("Play video", "Pause video")
# What the page notes by itself between two presses.
_PASSIVE = {Row.Kind.SEEN, Row.Kind.SCROLL}
_FAILURES: dict[str, tuple[str, ...]] = {
    Row.Kind.FAILED_CALL: ("method", "path", "status"),
    Row.Kind.APP_ERROR: ("message", "where"),
    Row.Kind.VIDEO_FAILED: ("video",),
}


def folded(lines: list[Line], visits: list[Visit], told: set[str], away: timedelta) -> list[Line]:
    """`lines` (in time order) with what belongs together as one line. `told`: the page loads that
    say why they leave the screen; a stretch as long as `away` is a leave, not a tab switch."""
    folding = _Folding(lines)
    folding.plays()
    folding.tabs(visits, told, away)
    folding.same_spot()
    folding.presses()
    folding.tab_after_tab()
    folding.failures(away)
    folding.words_left()
    return folding.lines


class _Folding:
    def __init__(self, lines: list[Line]) -> None:
        self.lines = lines

    def _swap(self, taken: Iterable[Line], made: Iterable[Line]) -> None:
        """Put the made lines in the place of those they hold."""
        gone = {id(one) for one in taken}
        kept = [one for one in self.lines if id(one) not in gone]
        self.lines = sorted([*kept, *made], key=lambda one: one.at)

    def plays(self) -> None:
        """A press of a play button with the play it began, and further presses while it loaded."""
        presses: dict[str, list[Line]] = defaultdict(list)
        for one in self.lines:
            if one.kind == Row.Kind.CLICK and _on_a_player(one) and one.page:
                presses[one.page].append(one)
        used: set[int] = set()
        taken, made = [], []
        for play in self.lines:
            if play.kind != Row.Kind.PLAY or play.details.get("auto"):
                continue
            said = play.details
            its = [
                one
                for one in presses[play.page]
                if id(one) not in used
                and one.details.get("area", "") == (said.get("area") or one.details.get("area", ""))
            ]
            before = [
                one for one in its if play.at - JUST_BEFORE <= one.at <= play.at + _JUST_AFTER
            ]
            if not before:
                continue
            press = before[-1]
            loading = words.length_of(said.get("waited"))
            again = [one for one in its if press.at < one.at <= play.at + loading + _JUST_AFTER]
            used |= {id(one) for one in (press, *again)}
            label = play.label
            if again:
                label += ", pressed again while it loaded"
                if not words.moved(said):
                    label += ", which stopped it"
            taken += [press, *again, play]
            made.append(fold([press, *again, play], label, like=play))
        self._swap(taken, made)

    def tabs(self, visits: list[Visit], told: set[str], away: timedelta) -> None:
        """A page hidden and shown again, with the press on a new-tab link that hid it; how long
        a page was on screen in all when it was left; and a page only glanced at."""
        by_id = {one.id: one for one in self.lines}
        links: dict[str, list[Line]] = defaultdict(list)
        busy: dict[str, int] = defaultdict(int)
        for one in self.lines:
            if one.kind in (Row.Kind.PAGE_LOADED, "visit_started", "visit_ended"):
                continue
            busy[one.page] += 1
            if _opens_a_tab(one):
                links[one.page].append(one)
        pages: dict[str, list[Visit]] = defaultdict(list)
        for visit in visits:
            pages[visit.page].append(visit)
        taken, made = [], []
        for page, stretches in pages.items():
            on_screen, before = timedelta(0), 0
            for number, visit in enumerate(stretches):
                left = by_id.get(f"visit-{visit.pk}-end")
                ended = visit.ended_at or visit.last_seen_at
                on_screen += ended - visit.started_at
                before += 1
                if left is None:
                    continue
                later = stretches[number + 1] if number + 1 < len(stretches) else None
                back = by_id.get(f"visit-{later.pk}-start") if later else None
                if later and back and later.started_at - ended < away:
                    press = _just_before(links[page], ended)
                    if press:
                        links[page].remove(press)
                    parts = [press, left, back] if press else [left, back]
                    taken += parts
                    made.append(_away(parts, press, left, back, visit, told))
                    continue
                opened = by_id.get(f"visit-{visit.pk}-start")
                how = visit.ended_how, page in told
                if before > 1:
                    label = words.visit_ended(*how, on_screen, on_page=True)
                    taken.append(left)
                    made.append(replace(left, label=label))
                elif opened and on_screen < _GLANCE and not busy[page]:
                    label = f"{opened.label} for {words.duration(on_screen)}"
                    taken += [opened, left]
                    made.append(fold([opened, left], label))
                on_screen, before = timedelta(0), 0
        self._swap(taken, made)

    def tab_after_tab(self) -> None:
        """One look away after another, with nothing done on the page in between."""
        runs: list[list[Line]] = []
        going = False
        for one in self.lines:
            if one.by != "owner" or one.kind in _PASSIVE:
                continue
            if one.kind != "away":
                going = False
            elif going and runs[-1][-1].page == one.page:
                runs[-1].append(one)
            else:
                runs.append([one])
                going = True
        many = [run for run in runs if len(run) > 1]
        made = []
        for run in many:
            gone = sum((one.over for one in run), timedelta(0))
            made.append(
                fold(
                    [stored for one in run for stored in one.folded or [one]],
                    f"Away from the tab {words.times(len(run))}, {words.duration(gone)} in all",
                    kind="away",
                    count=len(run),
                )
            )
        self._swap([one for run in many for one in run], made)

    def same_spot(self) -> None:
        """Quick presses on one spot where nothing can be pressed."""
        runs: list[list[Line]] = []
        for one in self.lines:
            if one.kind != Row.Kind.CLICK or one.folded or one.details.get("control") is not False:
                continue
            if _on_a_player(one):
                continue
            last = runs[-1] if runs else None
            if last and _spot(last[-1]) == _spot(one) and one.at - last[-1].at <= JUST_BEFORE:
                last.append(one)
            else:
                runs.append([one])
        quick = [
            run
            for run in runs
            if any(
                b.at - a.at <= JUST_BEFORE for a, b in zip(run, run[_SAME_SPOT - 1 :], strict=False)
            )
        ]
        self._swap(
            [one for run in quick for one in run],
            [
                fold(run, f"Tapped the same spot {len(run)} times, nothing there to press")
                for run in quick
            ],
        )

    def presses(self) -> None:
        """The same press on the same control, with nothing else done in between."""
        runs: list[list[Line]] = []
        going = False
        for one in self.lines:
            if one.by != "owner" or one.kind in _PASSIVE:
                continue
            if one.kind != Row.Kind.CLICK or one.folded or not _names_a_control(one):
                going = False
                continue
            last = runs[-1][-1] if going else None
            if last and _spot(last) == _spot(one) and one.at - last.at <= _AGAIN:
                runs[-1].append(one)
            else:
                runs.append([one])
            going = True
        again = [run for run in runs if len(run) > 1]
        self._swap(
            [one for run in again for one in run],
            [
                fold(run, words.pressed_again(run[0].details, len(run), run[-1].at - run[0].at))
                for run in again
            ],
        )

    def failures(self, away: timedelta) -> None:
        """The same failed call or error that goes on, whatever else was done meanwhile."""
        open_runs: dict[tuple[object, ...], list[Line]] = {}
        runs: list[list[Line]] = []
        for one in self.lines:
            names = _FAILURES.get(one.kind)
            if names is None:
                continue
            key = (one.kind, one.before_sign_in, *(str(one.details.get(name)) for name in names))
            run = open_runs.get(key)
            if run and one.at - _until(run[-1]) < away:
                run.append(one)
            else:
                open_runs[key] = run = [one]
                runs.append(run)
        many = [run for run in runs if len(run) > 1]
        made = []
        for run in many:
            count = sum(int(one.details.get("times") or 1) for one in run)
            over = max(_until(one) for one in run) - run[0].at
            said = run[0].details | {"times": count, "seconds": over.total_seconds()}
            row = Row(kind=run[0].kind, details=said)
            made.append(fold(run, words.recorded_label(row)[0], count=count, over=over))
        self._swap([one for run in many for one in run], made)

    def words_left(self) -> None:
        """Words left in the message box: it still held some when it was last looked at, and
        nothing was sent before the person typed there again or went away."""
        waiting: Line | None = None
        taken, made = [], []

        def left(line: Line) -> None:
            taken.append(line)
            made.append(replace(line, label=f"{line.label}, not sent"))

        for one in self.lines:
            if one.kind == Row.Kind.TYPING and one.details.get("area") == "Message box":
                waiting = one if one.details.get("chars") else None
            elif one.by == "owner" and one.kind in ("message", "fixes_sent", "page_pasted"):
                waiting = None
            elif one.kind == "visit_ended" and waiting and one.page == waiting.page:
                left(waiting)
                waiting = None
        self._swap(taken, made)


def _on_a_player(line: Line) -> bool:
    """A press of our play button, or on the video itself."""
    name = line.details.get("name")
    return name in _PLAY_NAMES or (name == "video" and line.details.get("control") is False)


def _opens_a_tab(line: Line) -> bool:
    said = line.details
    if line.kind != Row.Kind.CLICK or line.folded:
        return False
    return bool(said.get("new_tab")) or _an_old_picture(said)


def opens_a_file(line: Line) -> bool:
    """Whether a press opened a picture or a video by itself, in a new tab."""
    if line.kind != Row.Kind.CLICK:
        return False
    said = line.details
    known = said.get("what") or str(said.get("to") or "").startswith("/media/")
    return bool(said.get("new_tab") and known) or _an_old_picture(said)


def _an_old_picture(said: dict[str, Any]) -> bool:
    """Before a press said where its link leads, a link with no name was a picture that opens in a
    new tab (spec #2138)."""
    return said.get("role") == "link" and not said.get("name") and "to" not in said


def _just_before(presses: list[Line], moment: datetime) -> Line | None:
    near = [one for one in presses if moment - JUST_BEFORE <= one.at <= moment + _JUST_AFTER]
    return near[-1] if near else None


def _away(
    parts: list[Line], press: Line | None, left: Line, back: Line, visit: Visit, told: set[str]
) -> Line:
    gone = back.at - left.at
    long = words.duration(gone)
    if press:
        label = f"{press.label}, back after {long}"
        return fold(parts, label, like=press, over=back.at - min(press.at, left.at))
    lost = visit.page in told and not visit.ended_how
    label = f"No contact with the page for {long}" if lost else f"Away from the tab for {long}"
    return fold(parts, label, kind="away", over=gone)


def _spot(line: Line) -> tuple[object, ...]:
    said = line.details
    return (line.page, *(said.get(name) or "" for name in ("name", "role", "area", "to", "off")))


def _names_a_control(line: Line) -> bool:
    return line.details.get("control") is not False and bool(line.details.get("name"))


def _until(line: Line) -> datetime:
    return line.at + words.length_of(line.details.get("seconds"))
