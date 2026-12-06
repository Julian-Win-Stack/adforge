"""The plan's on-screen words, told when the Producer writes the words page."""

import re
from collections.abc import Sequence

from bs4 import BeautifulSoup, ParserRejectedMarkup, Tag
from bs4.element import NavigableString

from jobs.models import Job
from jobs.words_page import RenderedText, TimedText, TimelineCut, resolve_time

from .models import PLAN_DETAIL

WORDS_ADVICE = (
    "Words say what the picture cannot, such as who it is for or what it means. When the "
    "action explains itself, a scene needs none."
)
_NO_WORDS = {"", "none", "no", "nothing", "-", "no words"}


def planned_words(job: Job) -> list[str]:
    """Read the words in saved plan order, including scenes with no words."""
    detail = (job.chosen_plan or {}).get(PLAN_DETAIL) or {}
    words: list[str] = []
    for scene in detail.get("scenes") or []:
        line = str(scene.get("words_on_screen") or "").strip()
        words.append("" if line.lower().rstrip(".") in _NO_WORDS else line)
    return words


def planned_lines(job: Job) -> str:
    """List the planned lines with the anchors for their scenes."""
    words = planned_words(job)
    if not any(words):
        return ""
    lines = [
        "The on-screen words you planned, each tied to its scene. Show each line over its own "
        "scene: on at its cut's start, or a little after when a face has to be seen first, and "
        "off just before its cut ends. Use the anchors given, not seconds.",
    ]
    for number, line in enumerate(words, 1):
        if line:
            lines.append(
                f'- Scene {number}: "{line}" with data-start="cut:{number}:start" '
                f'data-end="cut:{number}:end-0.2"'
            )
        else:
            lines.append(f"- Scene {number}: no words.")
    return "\n".join([*lines, WORDS_ADVICE])


def _page_text(html: str) -> BeautifulSoup:
    try:
        page = BeautifulSoup(html, "html.parser")
    except ParserRejectedMarkup:
        return BeautifulSoup("", "html.parser")
    for tag in page.select("head, script, style, template, iframe, object, video, audio, [hidden]"):
        tag.decompose()
    for tag in page.select("br, p, div, section, article, li, h1, h2, h3, h4, h5, h6"):
        tag.insert_before(" ")
        tag.insert_after(" ")
    return page


def _is_timed(tag: Tag) -> bool:
    return tag.has_attr("data-start") or tag.has_attr("data-end")


def _own_text(tag: Tag) -> str:
    """Leave separately timed children's words to their own intervals."""
    words = [
        text
        for text in tag.strings
        if isinstance(text, NavigableString) and next(filter(_is_timed, text.parents), None) is tag
    ]
    return " ".join("".join(words).split())


def _timed_text(html: str, cuts: Sequence[TimelineCut], seconds: float) -> list[TimedText]:
    page = _page_text(html)
    visible_times: dict[int, tuple[float, float]] = {}
    lines: list[TimedText] = []
    for tag in page.find_all(True):
        start, end = visible_times.get(id(tag.parent), (0.0, seconds))
        if _is_timed(tag):
            try:
                given_start = resolve_time(str(tag.get("data-start", "0")), cuts, seconds)
                given_end = resolve_time(str(tag.get("data-end", str(seconds))), cuts, seconds)
            except ValueError:
                visible_times[id(tag)] = (seconds, 0.0)
                continue
            # The renderer fits and orders timing bounds before applying parent visibility.
            lower, upper = sorted((given_start, given_end))
            start, end = max(start, lower), min(end, upper)
            if start < end and (text := _own_text(tag)):
                lines.append(TimedText(text, start, end))
        visible_times[id(tag)] = (start, end)
    return lines


def lines_over_scenes(
    html: str,
    cuts: Sequence[TimelineCut],
    seconds: float,
    *,
    rendered: RenderedText | None = None,
) -> list[str]:
    """Report when each timed element with words plays and which cuts it overlaps."""
    timed = rendered.timed if rendered is not None else _timed_text(html, cuts, seconds)
    card_start = cuts[-1].end if cuts else seconds
    lines = []
    for line in timed:
        over = [
            f"scene {number}"
            for number, cut in enumerate(cuts, 1)
            if min(line.end, cut.end) > max(line.start, cut.start) + 0.01
        ]
        if line.end > max(line.start, card_start) + 0.01:
            over.append("the end card")
        where = ", ".join(over) if over else "no scene"
        lines.append(
            f'"{line.text}" plays from {line.start:g} to {line.end:g} seconds, over {where}.'
        )
    return lines


def missing_planned(html: str, job: Job, *, rendered: RenderedText | None = None) -> list[str]:
    """Name the planned lines whose words no longer appear on the page."""
    planned = planned_words(job)
    if not any(planned):
        return []
    text = " ".join(rendered.visible) if rendered is not None else _page_text(html).get_text()
    page = f" {_words_only(text)} "
    missing = []
    for number, line in enumerate(planned, 1):
        words = _words_only(line)
        if words and f" {words} " not in page:
            missing.append(f'Scene {number} planned "{line}"; the page does not show it.')
    return missing


def _words_only(text: str) -> str:
    return " ".join(re.findall(r"[\w']+", text.lower()))
