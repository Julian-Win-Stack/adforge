"""Seam B of the paste flow (spec #1640 part 2.11, filled by part 5): the pasted product brought
to its true size.

The core flow (`jobs.new_place`) calls `to_true_size` after any paste that lined up (tight or
loose), in a fresh picture and in one made from a pasted picture (`later`). It answers that the
picture stays (`Unchanged`), that it was resized smoothly around the product (`Resized`), or
that it can't be resized cleanly (`CannotResize`): then the flow asks the stand-in (seam S) at
the true size wanted. Until part 5 is built the picture stays as pasted and nothing is said.
"""

from dataclasses import dataclass

from .real_paste import Floats, MeasurePerson, PasteAgain, Pixels
from .true_size import Warp


@dataclass(frozen=True)
class Unchanged:
    """The picture stays as pasted. `said`: what is told about its size ("" for nothing);
    `true_scale`: the photo-to-frame scale at the product's true size, when known, kept with
    the picture so every later picture made from it is brought to the same size; `person`: the
    person measure's record, when one was made."""

    said: str = ""
    true_scale: float | None = None
    person: dict[str, object] | None = None


@dataclass(frozen=True)
class Resized:
    """The picture resized smoothly around the product: the new picture, photo pixels to frame
    pixels where the product now is, the warp (centre x, centre y, scale, inner and outer
    radius), what was done in plain words, the true scale and the person measure's record."""

    picture: Pixels
    matrix: Floats
    warp: Warp
    said: str
    true_scale: float
    person: dict[str, object] | None = None


@dataclass(frozen=True)
class CannotResize:
    """No smooth resize brings the product to its true size: why, in plain words; the
    photo-to-frame scale wanted; whether a person set it; the person measure's record."""

    said: str
    true_scale: float
    by_person: bool
    person: dict[str, object] | None = None


def to_true_size(
    *,
    photo: Pixels,
    soft: Pixels,
    body: Pixels,
    scene: Pixels,
    pasted: Pixels,
    matrix: Floats,
    paste_again: PasteAgain,
    laid: float,
    true_size: bool,
    measure_person: MeasurePerson | None,
    mm: float | None,
    later: bool,
    true_scale: float | None,
    drawing: str,
) -> Unchanged | Resized | CannotResize:
    """What becomes of the size of the product of `photo` (its cut-out's `soft` mask and its
    `body`) pasted over `scene` at `matrix` into `pasted`. `paste_again` pastes it again over a
    picture at another matrix (to grow it: the scene is resized first, then pasted). A fresh
    picture: `laid` is the scale the photo was laid at, at the product's true size when
    `true_size`. A `later` picture (made from a pasted one, stored at `drawing`): `true_scale`
    is the true scale handed in from the picture it was made from. `measure_person` (with the
    product's longest side `mm`) measures a person who wears or holds it."""
    if later:
        return Unchanged(true_scale=true_scale)
    return Unchanged(true_scale=laid if true_size else None)
