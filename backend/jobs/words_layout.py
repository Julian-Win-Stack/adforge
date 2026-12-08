"""Where the words page's centered words and end card land against the frame's middle."""

from collections.abc import Sequence
from typing import TypedDict

from .assembly import CARD_MIDDLE, FRAME_HEIGHT, FRAME_WIDTH, SAFE_BOTTOM

MIDDLE_ACROSS = CARD_MIDDLE
MIDDLE_DOWN = FRAME_HEIGHT // 2
# A centered line further than this from the middle across reads as off-center.
ACROSS_TOLERANCE = 10
# A card's words and pictures further than this from the middle down read as pushed.
DOWN_TOLERANCE = 30
# The tallest card that fits centered above the covered bottom strip.
TALLEST_CENTERED_CARD = 2 * (SAFE_BOTTOM - MIDDLE_DOWN)
# Lines whose centers are this close share one finding.
SAME_CENTER = 2
QUOTED = 60


class CenteredLine(TypedDict):
    """One painted text line of a block whose text is centered, in frame pixels."""

    text: str
    left: float
    right: float
    top: float
    bottom: float
    boxLeft: float
    boxRight: float
    # The same number for every line of one block on one page.
    block: int


type Box = tuple[float, float, float, float]


def _center(line: CenteredLine) -> float:
    return (line["left"] + line["right"]) / 2


def _quoted(lines: Sequence[CenteredLine]) -> str:
    texts = list(dict.fromkeys(line["text"][:QUOTED] for line in lines))
    quotes = [f"“{text}”" for text in texts]
    return quotes[0] if len(quotes) == 1 else f"{', '.join(quotes[:-1])} and {quotes[-1]}"


def _side(offset: int, before: str, after: str) -> str:
    return f"{abs(offset)} {before if offset < 0 else after}"


def _groups(lines: Sequence[CenteredLine]) -> list[list[CenteredLine]]:
    groups: list[list[CenteredLine]] = []
    for line in sorted(lines, key=_center):
        if groups and _center(line) - _center(groups[-1][0]) <= SAME_CENTER:
            groups[-1].append(line)
        else:
            groups.append([line])
    return groups


def across_findings(place: str, lines: Sequence[CenteredLine]) -> list[str]:
    """Name centered lines that land off the frame's middle across, by shared center."""
    off = [line for line in lines if abs(_center(line) - MIDDLE_ACROSS) > ACROSS_TOLERANCE]
    found = []
    for group in _groups(off):
        center = round(sum(map(_center, group)) / len(group))
        left = round(min(line["boxLeft"] for line in group))
        right = round(max(line["boxRight"] for line in group))
        several = len({line["text"] for line in group}) > 1
        found.append(
            f"{place}'s {'lines' if several else 'line'} {_quoted(group)} "
            f"{'are' if several else 'is'} centered at {center} across, in "
            f"{'boxes' if several else 'a box'} from {left} to {right}, "
            f"{_side(center - MIDDLE_ACROSS, 'left', 'right')} of the frame's middle "
            f"({MIDDLE_ACROSS})."
        )
    return found


def _is_ground(box: Box) -> bool:
    left, top, right, bottom = box
    return right - left >= FRAME_WIDTH * 0.9 and bottom - top >= FRAME_HEIGHT * 0.9


def down_finding(words: tuple[float, float] | None, pictures: Sequence[Box]) -> str | None:
    """Name an end card whose words and pictures sit off the frame's middle down, when the
    card is short enough to sit centered above the covered bottom strip."""
    spans = [] if words is None else [words]
    spans.extend((box[1], box[3]) for box in pictures if not _is_ground(box))
    if not spans:
        return None
    top = round(max(0, min(top for top, _ in spans)))
    bottom = round(min(FRAME_HEIGHT, max(bottom for _, bottom in spans)))
    middle = round((top + bottom) / 2)
    if bottom - top > TALLEST_CENTERED_CARD or abs(middle - MIDDLE_DOWN) <= DOWN_TOLERANCE:
        return None
    return (
        f"The end card's words and pictures run from {top} to {bottom} down, so its middle is "
        f"{middle}, {_side(middle - MIDDLE_DOWN, 'above', 'below')} the frame's middle "
        f"({MIDDLE_DOWN})."
    )
