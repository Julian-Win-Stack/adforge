"""Approved photo picker and label rules, pinned to their wording and behavior."""

import pytest

from jobs.photos import LABEL_INSTRUCTIONS, PICK_INSTRUCTIONS, PickedPhotos


def test_the_picker_reads_customer_videos_and_accepts_an_older_answer_without_them() -> None:
    older_answer = {
        "product": "Mug",
        "gallery_images": [1],
        "more_images": [],
        "notes": "",
        "face_images": [],
        "page_blocked": False,
        "gallery_videos": [2],
    }
    assert PickedPhotos.model_validate(older_answer).customer_videos == []
    answer = PickedPhotos.model_validate({**older_answer, "customer_videos": [1, 3]})
    assert (answer.gallery_videos, answer.customer_videos) == ([2], [1, 3])


@pytest.mark.parametrize(
    "name",
    # The shops and platforms the picker was tested on (CODING_STANDARDS.md).
    ["Glow Recipe", "Rare Beauty", "OUAI", "Shopify", "Amazon", "Woo", "Wix", "Squarespace"],
)
def test_the_photo_pickers_rules_name_no_shop(name: str) -> None:
    assert name.casefold() not in PICK_INSTRUCTIONS.casefold()


# (#273 point 9, Julian 2026-10-29 21:53, "yes. i agree with your pick"): a line-up is cut out
# and a chart never is, so a price table labelled a line-up had parts invented.
CHART_KIND = (
    "chart (a chart, table or diagram, even one that compares versions, sizes or bundles of "
    "this product)"
)
LINE_UP_KIND = "line-up (this product itself, shown as a picture, beside other products)"


@pytest.mark.parametrize(
    "words",
    [pytest.param(PICK_INSTRUCTIONS, id="picker"), pytest.param(LABEL_INSTRUCTIONS, id="label")],
)
def test_a_table_is_a_chart_and_a_line_up_shows_the_product_itself(words: str) -> None:
    assert CHART_KIND in words
    assert LINE_UP_KIND in words
    assert "comparison of versions" not in words
