"""Approved photo picker and label rules, pinned to their wording and behavior."""

import pytest

from jobs.photos import LABEL_INSTRUCTIONS, PICK_INSTRUCTIONS

# Julian approved keeping selling pictures across the whole page in #953 on Dec 1, 2026.
# He approved the customer-photo exclusions in #1305 on Dec 6, 2026.
PICKER_KEEP_RULE_AS_APPROVED = """\
Keep every selling picture, wherever it sits: the big photo at the top, the gallery and its \
thumbnails, photos in the description, lifestyle and in-use photos, how-to pictures, size \
charts, packaging and pictures of every version the shopper can choose. If the page sells \
two products together, keep the pictures of both. Keep pictures that show what this page \
sells next to other items and label them as a line-up, with where it stands (see target below).

Leave out cards made of words alone and distractions: rows sending the shopper to other \
products, any picture linking to another product's page, ads for something else, the shop logo, \
icons, badges, payment marks, and pictures in pop-ups and sign-up forms. If you're unsure \
whether a photo is a distraction, keep it.

Leave out photos from reviews, customer photos, buyer, creator, social, "shop the look" and \
shoppable sections, even when they show the product. That includes photos next to a buyer's \
name, rating or review."""

PICKER_SHOWN_BESIDE_AS_TESTED = """\
Three more kinds of picture come with the screenshots:

- Hidden pictures. Some numbered pictures could not be drawn in the screenshots because they \
sit inside a scroll box or behind a carousel slide, so you only see their number in the lists. \
Those are given to you as their own small pictures, labelled "I<n> (hidden)". The hidden-picture \
list says which box each one sits in and which drawn pictures share that box: a hidden picture \
that shares the gallery's box with gallery pictures is usually another gallery photo. Judge them \
by the same rules and answer with their I numbers in gallery_images or more_images.

- Official photos R1, R2, ... come from the shop's own gallery and can include photos the \
screenshot didn't show. Apply the same keep rules and put each kept R number in record_images \
when no picked I picture is a copy of that shot. Use the page itself to decide which I pictures \
to keep; use the official photos for finding copies and completing the gallery.

- Video players V1, V2, ... are the page's videos, each shown as its poster or first frame, \
with where it sits (box, position, and which pictures share its box). Answer gallery_videos \
with the V numbers of every video that sits in THIS product's own photo gallery: placed with \
the product photos, as one of the gallery's slides or thumbnails. Where a video sits decides, \
not what its frame shows: the frame only tells the players apart and is not used to judge what \
the video shows, which a later step does by watching it. The rules above apply only to pictures. \
Never leave out a gallery video because its frame looks like another product, shade or version. \
Never a video \
in a reviews, customer, creator, "shop the look", social or shoppable-video section, and never \
a muted background banner. Say in video_notes why you left out each video you did not pick."""


def test_the_photo_picker_keeps_selling_pictures_as_approved() -> None:
    assert PICKER_KEEP_RULE_AS_APPROVED in PICK_INSTRUCTIONS


def test_the_photo_picker_is_told_of_the_pictures_beside_the_screenshot_as_tested() -> None:
    assert PICK_INSTRUCTIONS.endswith("\n\n" + PICKER_SHOWN_BESIDE_AS_TESTED)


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
