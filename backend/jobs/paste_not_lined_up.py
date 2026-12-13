"""Seam A of the paste flow (spec #1640 part 2.11, filled by part 3): the picture model's copy of
the product didn't line up tightly with the photo, or wasn't found.

The core flow (`jobs.new_place`) calls `paste_not_lined_up` when `find_copy` gave no fit, or a
fit over the error limit. It gives back a loose paste (the real product pasted at a looser fit
with the copy's leftover covered) or a reason; the flow then asks the stand-in (seam S) with
`why` and that reason joined. Until part 3 is built it gives an empty reason, so the drawing is
kept as drawn with the line-up's reason (the behaviour before the seam).
"""

from dataclasses import dataclass

from .real_paste import Fit, Floats, Locate, PasteAgain, Pixels


@dataclass(frozen=True)
class LoosePaste:
    """The real product pasted at `fit`: the picture, how the copy was found (`found`, which
    ends with `, after: {why}`), what was off and what was covered in plain words (`loose`),
    and how to paste the product again at another matrix (for a resize, seam B)."""

    picture: Pixels
    fit: Fit
    found: str
    loose: str
    paste_again: PasteAgain


def paste_not_lined_up(
    *,
    photo: Pixels,
    body: Pixels,
    scene: Pixels,
    start: Floats,
    too_loose: Fit | None,
    why: str,
    locate: Locate | None,
    drawing: str,
) -> LoosePaste | str:
    """The real product of `photo` (its `body`) pasted over the drawing `scene` (stored at
    `drawing`) when its copy didn't line up tightly, or why not (empty: no reason to add).
    `start` lays the photo where it was put; `too_loose` is the fit found over the error limit
    (None when nothing was found); `why` says why it isn't lined up; `locate` boxes the copy
    when nothing else finds it. Never loses the picture: the flow keeps the drawing on a
    reason, and on an error."""
    return ""
