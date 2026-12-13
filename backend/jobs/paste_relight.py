"""Seam C of the paste flow (spec #1640 part 2.11, filled by part 6): the pasted product relit to
the picture's light.

The core flow (`jobs.new_place`) calls `relit_or_plain` last, on every picture in which it pasted
the real product at a place it found or chose. It gives back the picture to keep and what was
done in plain words. Until part 6 is built the plain paste is kept and nothing is said.
"""

from .models import Job
from .real_paste import Floats, Pixels


def relit_or_plain(
    *,
    job: Job | None,
    picture: Pixels,
    solid: Pixels,
    matrix: Floats,
    what: str,
    covered: Floats | None,
) -> tuple[Pixels, str]:
    """`picture` with its pasted product (the photo's `solid` laid by `matrix`) relit to the
    picture's light, and what was done in plain words; the plain paste when it can't be done.
    `what` names the step for its notice; `covered` is the stand-in's cover map (seam S), when
    the paste was a stand-in."""
    return picture, ""
