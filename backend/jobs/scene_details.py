"""Scene fields shared by plans and scene edits."""

from typing import Literal

TalkingStyle = Literal["selfie", "propped", "talking while doing it"]
ProductState = Literal["in its box", "out of the box", "in use", "beside its box"]
BOX_STATES = ("in its box", "beside its box")


def packaging_photo_number(number: int | None) -> int | None:
    """`number` as a packaging photo: a library number, which starts at 1, or None."""
    if number is not None and number < 1:
        raise ValueError("packaging_photo is a picture's library number, from 1, or null for none.")
    return number
