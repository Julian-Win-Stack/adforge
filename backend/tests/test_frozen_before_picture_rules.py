"""Approved rules for making a room and editing a scene's place."""

from jobs.scenes import (
    ROOM_ALONE_PROMPT,
    ROOM_FROM_PERSON_PROMPT,
)


def test_the_room_alone_is_ordered_to_hold_only_the_room() -> None:
    # Not graded yet, frozen as Julian decided it (spec 2 item 53, Oct 28 22:32): "the
    # room-alone picture holds only the room, nothing of the scene".
    assert (
        "Keep the room itself as it is: its walls, floor, surfaces and fittings. Take out every "
        "other thing, and every mark, stain or mess on what stays, so nothing of any scene is "
        "left."
    ) in ROOM_ALONE_PROMPT
    # The room taken out of her picture keeps it word for word (spec #401).
    assert (
        "Keep the room itself as it is: its walls, floor, surfaces and fittings. Take out every "
        "other thing, and every mark, stain or mess on what stays, so nothing of any scene is "
        "left."
    ) in ROOM_FROM_PERSON_PROMPT
