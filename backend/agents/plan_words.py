"""The plan's on-screen words, told when the Producer writes the words page."""

import re
from collections.abc import Sequence

from bs4 import BeautifulSoup, ParserRejectedMarkup, Tag
from bs4.element import NavigableString

from jobs import assembly, words_page
from jobs.models import Job
from jobs.words_page import RenderedText, TimedText, TimelineCut, resolve_time

from .models import PLAN_DETAIL

ON_SCREEN_WORDS = (
    "On-screen words, shot by shot. Picture the cut with no words and ask at each shot: with "
    "the sound off, what would a viewer not understand here?\n"
    "- The shot gets a short line if the answer is when, why, who it is for, what is at "
    'stake, or something that cannot be seen ("no extra supplies needed", "made to order").\n'
    "- The shot stays clean if the picture already answers it. A line that could be a "
    'caption of the picture ("She opens the box") is cut.\n'
    "- The first shot always gets a line that says the situation, on screen in the first "
    "second. An ad without a hook in the first second loses the viewer before the story "
    "starts.\n"
    '- A time jump gets a small label ("The next night", "11:40 PM") plus a visual cue in the '
    "shot, such as a dark window or a lamp, so the label confirms what the picture suggests. "
    "Never show the time as a clock or a phone screen in the footage: the video model garbles "
    "numbers and letters, so any words go on as on-screen text.\n"
    "- A reason (why they do it) gets a full line, because a picture shows actions, not "
    "motives. Show it instead only when a clear action can, like a hand pausing on a family "
    "photo before starting. Order: first see whether the shot can show it; if not, a small "
    "label for time or place; if not, a full line for the reason or stakes.\n"
    "- Emotional payoff shots stay clean: faces, reactions, the reveal. Words there compete "
    "with the moment that sells.\n"
    "- The end card always has the product and the call to action.\n"
    "- That comes to about 3 to 5 lines in 15 to 25 seconds, not one per shot. Neighbouring "
    "shots often share one line that spans the cut.\n"
    "- Two reads in one shot is too many, and a small label counts as a read: show the label "
    "first, then the line after it goes, or put the label on the cut and the line on the "
    "next shot.\n"
    "- Too many words: a line describes what is already visible; two reads overlap in one "
    "shot, or a line goes before it can be read aloud once; a face or the product label is "
    "covered; more than about one line every 3 to 4 seconds. Cut in this order: lines that "
    "describe the picture; adjectives and repeated benefits; two lines merged into one; a "
    "time label the shot already shows clearly. Never cut the hook, a reason or time jump "
    "the story needs, the shop's offer, or the call to action.\n"
    "- When someone speaks, the speech already shows as captions, so the same question gives "
    "fewer lines: add a line only for what the voice does not say, never a repeat of the "
    "speech. When no one speaks, the words carry the story.\n"
    "- The owner's lines are used word for word, and claims, prices, sizes and offers come "
    "only from them or their page. Add only story lines: the opening situation, time labels, "
    "a reason; never a claim, number or promise they did not give. Every line not in the "
    "owner's own words is one you added, small time labels included. Tell the owner in one "
    "line of your reply which lines you added and where, for example: \"I added 'Due Friday' "
    "at 0:00 and 'The next night' at 0:09 to carry the story; everything else is your "
    'wording." If they want their lines only, use theirs and carry the story with shot '
    "choices."
)
WORDS_ADVICE = "Choose and place the lines by the on-screen words advice for the words page."
_NO_WORDS = {"", "none", "no", "nothing", "-", "no words"}
_OVER_FOOTAGE = "The words are drawn over the finished footage and cannot move the product"
WORDS_NEED_ROOM = (
    f"{_OVER_FOOTAGE}, so a shot that carries words needs an empty area for them in its picture."
)


def _percent(pixels: int, of: int) -> str:
    return f"{round(100 * pixels / of)}%"


_APP_STRIPS = (
    f"the top {_percent(words_page.SAFE_TOP, assembly.FRAME_HEIGHT)}, "
    f"the bottom {_percent(assembly.FRAME_HEIGHT - assembly.SAFE_BOTTOM, assembly.FRAME_HEIGHT)} "
    f"and the right {_percent(assembly.SAFE_RIGHT, assembly.FRAME_WIDTH)} of the frame"
)


def _line(words: object) -> str:
    line = str(words or "").strip()
    return "" if line.lower().rstrip(".") in _NO_WORDS else line


def planned_words(job: Job) -> list[str]:
    """Read the words in saved plan order, including scenes with no words."""
    detail = (job.chosen_plan or {}).get(PLAN_DETAIL) or {}
    return [_line(scene.get("words_on_screen")) for scene in detail.get("scenes") or []]


# The clear band a picture leaves for its line: the 96 px opening line on two lines, in its box,
# was measured at 290 px tall, and a centred line stays clear of the right strip on both sides.
BAND_HEIGHT = f"about {_percent(290, assembly.FRAME_HEIGHT)} of the frame's height"
_BAND_WIDTH = _percent(assembly.FRAME_WIDTH - 2 * assembly.SAFE_RIGHT, assembly.FRAME_WIDTH)
_WORDS_BAND = f"a clear band {BAND_HEIGHT} and {_BAND_WIDTH} of its width, centred across"
# Sent until spec #2125. Kept for saved chats, which keep the words they were sent (ADR 0026).
DEC25_ROOM_FOR_WORDS = (
    f"{_OVER_FOOTAGE}, so a shot framed with the product in the middle leaves them no clear "
    "place. When you draw each of these shots, place the product so an empty area is left "
    "for its line, and say where in the picture request. Keep that area out of the strips the "
    f"apps cover: {_APP_STRIPS}."
)
ROOM_FOR_WORDS = (
    f"{_OVER_FOOTAGE}, so a shot framed with the product in the middle leaves them no clear "
    "place. The words are shown large, up to two lines, so when you draw each of these shots, "
    f"place the product and any face so {_WORDS_BAND}, is left for its line, and say where in the "
    "picture request. A plain part of the place fills it, such as wall, sky or floor. Keep the "
    f"band out of the strips the apps cover: {_APP_STRIPS}."
)
# Sent until spec #2125. Kept for saved chats, which keep the words they were sent (ADR 0026).
DEC25_ROOM_CHECK = (
    'This scene carries the planned words "{line}". Check that the picture leaves an empty '
    "area for them, clear of the product and faces: a picture is cheaper to change now than "
    "after the clip is filmed. "
)
ROOM_CHECK = (
    'This scene carries the planned words "{line}", shown large. Check that the picture leaves '
    f"{_WORDS_BAND}, for them, clear of the product and faces and out of the strips the apps "
    "cover: a picture is cheaper to change now than after the clip is filmed. "
)
ADDED_LINES = (
    "In your reply about this plan, name each of these lines that is not in the owner's own "
    "words, small time labels included, in one line, for example: \"I added 'Due Friday' at "
    "0:00 and 'The next night' at 0:09 to carry the story; everything else is your wording.\" "
    "When every line is theirs, say nothing about it."
)
WHERE_WORDS_SIT = (
    "Put each line in the clear area of each shot, off the product and faces. It may sit on "
    "the product only when the product fills almost the whole frame, since there is no other "
    "place and a smaller product would be hidden. When the product or camera moves, use a "
    "place the product never reaches while the line is on, or show the line when that place "
    "is clear. "
)
WORD_SIZES = (
    "Size the words to be read on a phone, as CSS font-size on the 1080 by 1920 frame: the "
    "opening line about 96 px, every other full line about 80 px, a small label (a time, a "
    "place) about 64 px, and nothing under 60 px. A centred line holds about 17 letters at "
    "96 px, 20 at 80 px and 25 at 64 px. When a line has no room at its size, try these in "
    "order: break it onto two lines; move it to another clear spot or another moment of the "
    "same shot; say it in fewer words; put it on the next shot, though it was planned for this "
    "one; and only last make it smaller, never under 60 px. The owner's own lines and a quoted "
    "review keep every word, so they wrap, move or go smaller instead. A line never covers a "
    "face or the product to make room. "
)


def room_for_words(scenes: Sequence[object]) -> str:
    """Tell the plan step which shots carry words and that their pictures need room."""
    words = [_line(line) for line in scenes]
    if not any(words):
        return ""
    lines = [
        "\n\nThis plan puts on-screen words over these scenes:",
        *(f'- Scene {number}: "{line}"' for number, line in enumerate(words, 1) if line),
        ROOM_FOR_WORDS,
        ADDED_LINES,
    ]
    return "\n".join(lines)


def room_for_scene(scene: int, words: str | None) -> str:
    """Tell an edit's answer that a scene now carries words and its picture needs room."""
    line = _line(words)
    if not line:
        return ""
    return "\n".join(
        [
            "\n\nThis plan puts on-screen words over this scene:",
            f'- Scene {scene}: "{line}"',
            ROOM_FOR_WORDS,
        ]
    )


def room_check(job: Job, scene: int) -> str:
    """Repeat a shot's planned words when its starting picture comes back."""
    words = planned_words(job)
    # Scene edits move the plan's words with their scenes (`jobs.plan_edits`), but an ad
    # edited before they did may not match, and then no line can be tied to this scene.
    if len(words) != job.scenes.count() or not 0 < scene <= len(words) or not words[scene - 1]:
        return ""
    return ROOM_CHECK.format(line=words[scene - 1])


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
