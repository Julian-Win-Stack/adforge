"""Seam B of the paste flow (spec #1640 part 2.11, filled by part 5): the pasted product brought
to its true size.

The core flow (`jobs.new_place`) calls `to_true_size` after any paste that lined up (tight or
loose), in a fresh picture and in one made from a pasted picture (`later`). It answers that the
picture stays (`Unchanged`), that it was resized smoothly around the product (`Resized`), or
that it can't be resized cleanly (`CannotResize`): then the flow asks the stand-in (seam S) at
the true size wanted.

The picture model draws its copy of a product laid at its true size 0.67 to 1.7 times that size
(15 tries), and frames people the way it likes, not at the frame width asked. So when a person
wears or holds the product, that person as drawn sets its true size (5.4); else the frame does.
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

import numpy as np

from .body_measure import BodyScale
from .real_paste import Floats, MeasurePerson, PasteAgain, Pixels, as_picture, at, floats, scale_of
from .real_photo import save_picture
from .true_size import (
    ABOUT_RIGHT,
    SOLID,
    WARP_INNER,
    WARP_INNER_OWN_CENTRE,
    WARP_LEAST,
    WARP_MOST,
    Warp,
    beside_person,
    cannot_line,
    floored,
    grow_back_line,
    near_enough,
    recorded,
    resized_line,
    strand_anchor,
    warp_about,
    warp_ring,
)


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
    if not (body > SOLID).any():
        return Unchanged(true_scale=true_scale if later else laid if true_size else None)
    longest = _longest(body)
    found = scale_of(matrix)
    resize = partial(_resized, photo, soft, body, scene, pasted, matrix, paste_again)
    if later:
        return _later(resize, longest, measure_person, mm, true_scale, drawing)
    true_at = laid if true_size else None
    person: dict[str, object] | None = None
    by_person = rough = grow_back = about_right = False
    if measure_person is not None and mm:
        measured = measure_person(save_picture(as_picture(pasted), "new-place-measured.png"))
        if measured is not None:
            person = {"measure": measured if isinstance(measured, str) else measured.form()}
            # A person who can't be measured: left as drawn, nothing said, even when laid at
            # true size. A measured person sets the size; never a frame-based shrink then.
            true_at = None
            if isinstance(measured, BodyScale):
                rough = measured.rough
                body_at = mm / 10 * measured.per_cm / longest
                person["true_px"] = round(mm / 10 * measured.per_cm, 1)
                person["s_asked"] = round(body_at / found, 3)
                if body_at < found and not near_enough(
                    body_at / found, by_person=True, rough=rough
                ):
                    true_at, by_person = body_at, True
                else:
                    about_right = near_enough(body_at / found, by_person=True, rough=rough)
                    # Drawn smaller than its true size next to the person: grown to it, judged
                    # and said with the frame's tolerance and words.
                    if body_at > found:
                        true_at, grow_back = body_at, True
    said = ABOUT_RIGHT if about_right else ""
    if true_at is None:
        return Unchanged(said=said, person=_done(person, 1.0))
    done = resize(true_at, by_person=by_person, grow_back=grow_back, rough=rough)
    if done is None:
        return Unchanged(said=said, true_scale=true_at, person=_done(person, 1.0))
    if isinstance(done, str):
        return CannotResize(done, true_at, by_person or grow_back, _done(person, 1.0))
    out, sized, warp, words = done
    return Resized(out, sized, warp, words, true_at, _done(person, warp[2]))


# What `to_true_size` (5.6) gives: the resized picture, the product's new matrix, the warp and
# what was done; None when near enough; or why it can't be resized.
_Done = tuple[Pixels, Floats, Warp, str] | str | None


def _later(
    resize: Callable[..., _Done],
    longest: int,
    measure_person: MeasurePerson | None,
    mm: float | None,
    true_scale: float | None,
    drawing: str,
) -> Unchanged | Resized | CannotResize:
    """A picture made from a pasted one (5.7): its own person, measured on the model's drawing,
    sets the size when they give a scale (the camera may have moved); else the true scale of
    the picture it was made from."""
    by_person = False
    if measure_person is not None and mm:
        measured = measure_person(drawing)
        if isinstance(measured, BodyScale):
            true_scale, by_person = mm / 10 * measured.per_cm / longest, True
    if true_scale is None:
        return Unchanged()
    done = resize(true_scale, by_person=by_person, grow_back=False, rough=False)
    if done is None:
        return Unchanged(true_scale=true_scale)
    if isinstance(done, str):
        return CannotResize(done, true_scale, by_person)
    out, sized, warp, words = done
    return Resized(out, sized, warp, words, true_scale)


def _resized(
    photo: Pixels,
    soft: Pixels,
    body: Pixels,
    scene: Pixels,
    pasted: Pixels,
    matrix: Floats,
    paste_again: PasteAgain,
    laid: float,
    *,
    by_person: bool,
    grow_back: bool,
    rough: bool,
) -> _Done:
    """The picture resized smoothly around the product pasted at `matrix` until it is its true
    size (photo-to-frame `laid`), or as near as WARP_LEAST to WARP_MOST allows (5.6)."""
    found = scale_of(matrix)
    wanted = laid / found
    longest = _longest(body)
    goal = floored(longest * found, longest * laid) / (longest * found)
    if near_enough(goal, by_person=by_person, rough=rough):
        return None
    beside = beside_person(rough=rough) if by_person else ""
    scale = float(np.clip(goal, WARP_LEAST, WARP_MOST))
    # Shrinking: paste first, then shrink with the picture (crisper). Growing: the scene is
    # grown first and the product pasted after.
    shrink = scale < 1
    picture = pasted if shrink else scene
    ys, xs = np.nonzero(body > SOLID)
    points = floats(np.column_stack([xs, ys])) @ matrix[:, :2].T + matrix[:, 2]
    middle = floats([(xs.min() + xs.max() + 1) / 2, (ys.min() + ys.max() + 1) / 2])
    anchor = strand_anchor(soft, body)
    centres = [(at(matrix, anchor), WARP_INNER)]
    if float(np.hypot(*(anchor - middle))) > 1:
        centres.append((at(matrix, middle), WARP_INNER_OWN_CENTRE))
    ring = warp_ring(picture, centres, points, scale)
    if isinstance(ring, str):
        if grow_back:
            return grow_back_line(1 / wanted, ring)
        return cannot_line(1 / wanted, ring, beside)
    cx, cy, inner, outer = ring
    sized = floats(
        np.hstack([matrix[:, :2] * scale, (scale * (matrix[:, 2] - [cx, cy]) + [cx, cy])[:, None]])
    )
    if shrink:
        out = warp_about(pasted, (cx, cy), scale, inner, outer)
    else:
        again = paste_again(warp_about(scene, (cx, cy), scale, inner, outer), sized)
        if again is None:
            return (
                f"the model drew the product {1 / wanted:.2f} times its true size{beside}; "
                "once resized its copy's leftover was too much to cover, so it is at the "
                "model's size"
            )
        out = again
    return (
        out,
        sized,
        recorded(cx, cy, scale, inner, outer),
        resized_line(1 / wanted, wanted / scale, beside),
    )


def _longest(body: Pixels) -> int:
    """The body's longer side in photo pixels."""
    ys, xs = np.nonzero(body > SOLID)
    return max(int(ys.max() - ys.min()), int(xs.max() - xs.min())) + 1


def _done(person: dict[str, object] | None, scale: float) -> dict[str, object] | None:
    """The person record with the scale the warp made (1.0 when none)."""
    return None if person is None else {**person, "s_done": scale}
