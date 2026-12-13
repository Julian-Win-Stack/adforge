"""Seam S of the paste flow (spec #1640 part 2.11, filled by part 4): the stand-in paste. The
picture model's copy of the product is covered with the surface around it and the real product
pasted over its place.

The core flow (`jobs.new_place`) calls `paste_over_copy` when seam A gave a reason (the copy
didn't line up at all), or when seam B can't bring the product to its true size by a smooth
resize (then `locate` answers the copy's known place with no call). Until part 4 is built it
gives an empty reason, so the picture stays as it was at that point.
"""

from dataclasses import dataclass

from .real_paste import Floats, Locate, MeasurePerson, Pixels


@dataclass(frozen=True)
class StandIn:
    """The real product pasted over the covered copy: the picture, photo pixels to frame pixels
    where it was pasted (`matrix`), the photo's pasted `solid` (body plus its own thin part,
    0/255), what was done in plain words (`loose`), whether it was pasted at a true size
    (`true_size`), and the cover map (0..1 a frame pixel, how much the cover replaced) for the
    relight (seam C)."""

    picture: Pixels
    matrix: Floats
    solid: Pixels
    loose: str
    true_size: bool
    covered: Floats | None


def paste_over_copy(
    *,
    photo_key: str,
    photo: Pixels,
    soft: Pixels,
    body: Pixels,
    scene: Pixels,
    drawing: str,
    why: str,
    locate: Locate | None,
    measure_person: MeasurePerson | None,
    mm: float | None,
    true_scale: float | None,
    by_person: bool,
) -> StandIn | str:
    """The real product of the photo at `photo_key` (`photo`, its cut-out's `soft` mask and its
    `body`) pasted over the copy in the drawing `scene` (stored at `drawing`), or why not
    (empty: no reason to add). `why` says why the stand-in is asked; `locate` boxes the copy
    (by the copy finder, or at its known place); the size is by the person `measure_person`
    measures (with the product's longest side `mm`), else `true_scale` (photo to frame; set by
    a person when `by_person`), else the copy's own."""
    return ""
