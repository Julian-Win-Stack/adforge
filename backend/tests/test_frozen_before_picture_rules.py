"""Approved room and presenter picture rules, pinned to their wording and behavior."""

import pytest

from jobs.scenes import (
    BEFORE_PICTURE_INSTRUCTIONS,
    PERSON_IN_ROOM_PROMPT,
    ROOM_ALONE_PROMPT,
    ROOM_FROM_PERSON_PROMPT,
)

FROZEN = [
    pytest.param(
        "Every problem any scene shows or the product fixes, on those things, as it looks "
        "before: all of them, even those only one scene names,",
        id="A19 the before-picture holds every scene's problem (round 3 #8 s3 FAIL)",
    ),
    pytest.param(
        "No product, no person and no hand: each scene's own picture adds them, the product "
        "from its shop photo and the presenter from the portrait.",
        id="A19 the before-picture has no product or person (before-picture test round 2 all 8 "
        "PASS)",
    ),
]


@pytest.mark.parametrize("sentence", FROZEN)
def test_a_proven_rule_is_still_in_its_prompt_word_for_word(sentence: str) -> None:
    assert sentence in BEFORE_PICTURE_INSTRUCTIONS


def test_the_person_in_room_picture_is_ordered_to_show_the_presenter_relaxed_only() -> None:
    # Not graded yet, frozen as Julian ordered it (Oct 28 17:37, "just standing straight in
    # that room. that's it."; spec #210 point 12): an order, not a ban. The relaxed pose and
    # the realism words replace "stands straight and still, hands at their sides" (Julian,
    # Nov 6, spec #401: she looked pasted on).
    assert (
        "The person stands in the room in a relaxed, natural pose, and nothing else happens."
    ) in PERSON_IN_ROOM_PROMPT
    assert (
        "lit only by its own lights: no ring light, no studio light, no beauty filter and no "
        "background blur."
    ) in PERSON_IN_ROOM_PROMPT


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
