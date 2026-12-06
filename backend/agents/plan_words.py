"""The on-screen words the plan put on each scene, told where the words page is written."""

import re
from collections.abc import Sequence
from html.parser import HTMLParser
from typing import Any

from jobs import words_page
from jobs.models import Job

WORDS_ADVICE = (
    "Words say what the picture cannot, such as who it is for or what it means. When the "
    "action explains itself, a scene needs none."
)
_NONE = {"", "none", "no", "nothing", "-", "no words"}


def planned_words(job: Job) -> list[str]:
    """Each planned scene's on-screen words in plan order; "" for a scene with none."""
    detail = (job.chosen_plan or {}).get("plan_detail") or {}
    words = []
    for scene in detail.get("scenes") or []:
        line = str(scene.get("words_on_screen") or "").strip()
        words.append("" if line.lower().strip(".") in _NONE else line)
    return words


def planned_lines(job: Job) -> str:
    """The plan's lines listed back with the cut anchors that tie each one to its scene."""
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
    lines.append(WORDS_ADVICE)
    return "\n".join(lines)


class _TimedText(HTMLParser):
    """Each element with a data-start: its text and its start and end values."""

    def __init__(self) -> None:
        super().__init__()
        self.open: list[tuple[str, dict[str, str], list[str], int]] = []
        self.depth = 0
        self.found: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "img", "meta", "link", "hr", "input", "source"}:
            return
        self.depth += 1
        values = {name: value or "" for name, value in attrs}
        if "data-start" in values:
            self.open.append((tag, values, [], self.depth))

    def handle_endtag(self, tag: str) -> None:
        if self.open and self.open[-1][3] == self.depth:
            _, values, text, _ = self.open.pop()
            said = " ".join(" ".join(text).split())
            if said:
                self.found.append((said, values["data-start"], values.get("data-end", "")))
        self.depth -= 1

    def handle_data(self, data: str) -> None:
        for _, _, text, _ in self.open:
            text.append(data)


def lines_over_scenes(html: str, cuts: Sequence[Any], seconds: float) -> list[str]:
    """One line per timed text on the page: when it plays and which scenes it plays over."""
    parser = _TimedText()
    try:
        parser.feed(html)
    except AssertionError, ValueError:
        return []
    told = []
    card_start = cuts[-1].end if cuts else seconds
    for text, start_value, end_value in parser.found:
        try:
            start = words_page._second(start_value.strip(), cuts, seconds)
            end = words_page._second(end_value.strip(), cuts, seconds) if end_value else seconds
        except ValueError:
            continue
        over = [
            f"scene {number}"
            for number, cut in enumerate(cuts, 1)
            if cut.start < end - 0.01 and cut.end > start + 0.01
        ]
        if end > card_start + 0.01:
            over.append("the end card")
        where = ", ".join(over) if over else "no scene"
        told.append(f'"{text}" plays from {start:g} to {end:g} seconds, over {where}.')
    return told


def missing_planned(html: str, job: Job) -> list[str]:
    """Planned lines the page does not show, by scene."""
    page = _words_only(re.sub(r"<[^>]*>", " ", html))
    return [
        f'Scene {number} planned "{line}"; the page does not show it.'
        for number, line in enumerate(planned_words(job), 1)
        if line and _words_only(line) not in page
    ]


def _words_only(text: str) -> str:
    return " ".join(re.findall(r"[\w']+", text.lower()))
