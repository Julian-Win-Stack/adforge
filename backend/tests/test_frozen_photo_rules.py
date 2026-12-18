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


def test_the_plan_box_explains_which_real_picture_to_start_from() -> None:
    from jobs.plan_form import PHOTO_THIS_WAY_BOX

    assert PHOTO_THIS_WAY_BOX == (
        "For a shot that shows the product: the library number of the photo that shows the "
        "product THIS way: used, worn, held, open, or next to a person or thing at its real "
        "size, the way this shot shows it. A shop photo, a frame of a page video, or a "
        "picture the owner sent in this chat. Another colour of the product is fine. It is "
        "not a photo of this exact shot: a photo that shows how the product sits on a hand, a "
        "body or a thing in use counts even when its person, room, angle and colour differ. "
        "Code starts this shot's picture FROM that photo (keeping how the product is used, "
        "where it sits and how big it is) and repaints the person, room, light and the "
        "product's colour. With use_shop_photo's method draw_around the photo itself stays in "
        "the frame and only the scene around it is drawn. A picture drawn from product-alone "
        "photos and words makes the picture model guess how the product is used, how big it "
        'is next to a person and its thin parts. "none" when no photo shows it this way. Null '
        "for a shot that does not show the product."
    )
