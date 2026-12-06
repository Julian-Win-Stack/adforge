"""Which words in a quoted shot request ask for a permission the box can give."""

import pytest

from agents.product_shot_request import asked_for
from jobs.plan_form import ShotPermission


@pytest.mark.parametrize(
    "words",
    [
        "Open on a close-up of the rim with steam rising in the background.",
        "Place it next to a coffee cup.",
        "Show it on a wooden surface by the window.",
        "Show the handle from the side.",
    ],
)
def test_a_described_shot_asks_for_nothing(words: str) -> None:
    assert asked_for(words, scene=1, photo=None) == ShotPermission(0)


@pytest.mark.parametrize(
    ("words", "permission"),
    [
        ("Use the plain shop photo for this shot.", ShotPermission.SETTING),
        ("Keep a plain white background.", ShotPermission.SETTING),
        ("Use photo 3 as it is.", ShotPermission.SETTING),
        ("Use this photo.", ShotPermission.SETTING),
        ("I'd like the same angle twice.", ShotPermission.REPEAT_VIEW),
        ("Keep the shot still and let only the camera move.", ShotPermission.STILL_MOTION),
    ],
)
def test_a_request_for_one_of_the_three_things_asks_for_it(
    words: str, permission: ShotPermission
) -> None:
    assert asked_for(words, scene=1, photo=3) & permission
