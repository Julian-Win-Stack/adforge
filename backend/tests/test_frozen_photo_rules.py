"""Approved photo picker and label rules, pinned to their wording and behavior."""

import pytest

from jobs.photos import LABEL_INSTRUCTIONS, PICK_INSTRUCTIONS, PickedPhotos

PICKER_SHOWN_BESIDE_AS_TESTED = """\
Three more kinds of picture come with the screenshots:

- Hidden pictures. Some numbered pictures could not be drawn in the screenshots because they \
sit inside a scroll box or behind a carousel slide, so you only see their number in the lists. \
Those are given to you as their own small pictures, labelled "I<n> (hidden)". The hidden-picture \
list says which box each one sits in and which drawn pictures share that box: a hidden picture \
that shares the gallery's box with gallery pictures is usually another gallery photo. Judge them \
by the same rules and answer with their I numbers in gallery_images or more_images.

- Official photos R1, R2, ... are the shop's own gallery list and can include photos the \
screenshot didn't show. Every one of them is kept, so put every R number in record_images and \
give each an entry in pictures: label it for what it shows, even when that is another product, \
a card or packaging, and give it the copy_group of the I picture it is a copy of. Use the page \
itself to decide which I pictures to keep.

- Video players V1, V2, ... are the page's videos, each shown as its poster or first frame, \
with where it sits (box, position, and which pictures share its box). Answer gallery_videos \
with the V numbers of every video that sits in THIS product's own photo gallery: placed with \
the product photos, as one of the gallery's slides or thumbnails. Where a video sits decides, \
not what its frame shows: the frame only tells the players apart and is not used to judge what \
the video shows, which a later step does by watching it. The rules above apply only to pictures. \
Never leave out a gallery video because its frame looks like another product, shade or version. \
A video in \
a reviews, customer, buyer, creator, social or shoppable-video section of this product's own \
page is not a gallery video: answer it in customer_videos. Never a video in a "shop the look" \
row or any row that sends the shopper to other products, and never a muted background banner. \
Say in video_notes why you left out each video you did not pick.

customer_videos: the V numbers of every video that sits in a reviews, customer, buyer, creator, \
social or shoppable-video section of THIS product's own page. Where it sits decides, as for \
gallery videos; a later step watches it and leaves it out when it doesn't show this product. \
A video is in gallery_videos or customer_videos, never both."""


def test_the_photo_picker_is_told_of_the_pictures_beside_the_screenshot_as_tested() -> None:
    assert PICK_INSTRUCTIONS.endswith("\n\n" + PICKER_SHOWN_BESIDE_AS_TESTED)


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
