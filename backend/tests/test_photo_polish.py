"""Polishing retains the fitted source and gets the design from the clearest real photos."""

import pytest

from jobs import photo_polish, product_look
from jobs.photo_quality import PhotoMeasure


@pytest.mark.parametrize(("width", "expected"), [(498, 249), (500, 250)])
def test_the_product_detail_uses_the_longer_dimension_before_enlargement(
    width: int, expected: int
) -> None:
    measured = PhotoMeasure(
        width=width,
        height=300,
        measured_width=width,
        measured_height=300,
        enlargement=2,
    )
    box = product_look.Box(left=0, right=1, top=0.2, bottom=0.7)
    assert photo_polish.pixels_across(box, measured) == expected


def test_polish_distinguishes_same_side_guides_from_other_sides() -> None:
    prompt = photo_polish.request("mug", guides=6, same_side=4)
    assert "Images 2 to 5 show the same side" in prompt
    assert "The others show other sides" in prompt
    assert "Keep the camera framing." in prompt


def test_polish_uses_the_fitted_photo_when_its_side_has_no_guide() -> None:
    assert "Keep that side as image 1 shows it" in photo_polish.request("mug", 1, 0)
    assert photo_polish.request("mug", 0) == photo_polish.REQUEST.format(product="mug")
