"""Shop-model redraws require a drawn scene without a saved presenter."""

import pytest

from jobs.models import Scene
from jobs.plan_form import OnScreen, StartsFrom
from jobs.scene_paths import can_redraw_shop_model


@pytest.mark.parametrize(
    ("on_screen", "starts_from", "saved_person", "eligible"),
    [
        ("product", "drawn", False, True),
        ("using", "drawn", False, True),
        ("product", "real_photo", False, False),
        ("using", "drawn", True, False),
    ],
)
def test_a_drawn_scene_without_named_people_can_redraw_a_shop_model(
    on_screen: OnScreen, starts_from: StartsFrom, saved_person: bool, eligible: bool
) -> None:
    scene = Scene(
        on_screen=on_screen,
        starts_from=starts_from,
        saved_person_in_shot=saved_person,
        purpose="Show someone using the product.",
    )
    assert can_redraw_shop_model(scene) is eligible
