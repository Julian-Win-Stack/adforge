"""Approved photo picker and label rules, pinned to their wording and behavior."""

import pytest

from agents.one_agent_pictures import CUT_OFF_PAINT
from agents.one_agent_scenes import CUT_NOT_LAID
from agents.scene_agent.small_in_frame import CUT_FILM_FACT, line
from jobs.models import Job
from jobs.photos import LABEL_INSTRUCTIONS, PICK_INSTRUCTIONS, PickedPhotos
from jobs.product_edges import LIST_FACT
from jobs.real_pictures import CUT_SHOT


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


def test_cut_photo_facts_are_word_for_word() -> None:
    assert LIST_FACT == (
        "A picture that cuts the product off can still be kept as the shot. The picture model "
        "and the video model make up whatever a picture does not hold, so each side is told "
        "apart: on the sides where the product is whole, the picture can be widened or drawn "
        "around (use_shop_photo with extend or draw_around); beside an edge where the product "
        "leaves the picture, a wider picture or a move that shows past that edge (a pull back, "
        "a pan or tilt toward it, a person stepping back, the product moving so the missing "
        "part comes into view) gets a made-up part of the product. Movement that stays inside "
        "the picture keeps the product as photographed."
    )
    assert CUT_FILM_FACT == (
        "This picture is a real picture that cuts the product off at the {edges}. The video "
        "model makes up whatever the picture does not hold, so a move that shows past that "
        "edge (a pull back, a pan or tilt toward it, a person stepping back, the product "
        "moving so the missing part comes into view) or an end picture drawn wider shows a "
        "made-up part of the product. Movement that stays inside the picture keeps it as "
        "photographed."
    )


def test_a_cut_photo_with_no_identified_edge_still_warns_before_filming() -> None:
    answer = line(Job(), {"real_product": True, "real_product_cut": ["unknown"]})
    assert CUT_FILM_FACT.format(edges="edge or edges it touches") in answer


def test_cut_photo_plan_and_crop_choices_are_word_for_word() -> None:
    assert CUT_SHOT == (
        "real picture {number} shows the product this way but {why}, so code does not draw around "
        "it: drawing this scene draws a new picture starting from it.{whole} To keep the real "
        "product, name a picture that shows the whole product, or start the shot from picture "
        "{number} as it is (use_shop_photo, library_item {number}, method crop)."
    )
    assert CUT_NOT_LAID == (
        "Scene {scene}: real picture {photo} {why}, so code did not draw around it: beside an edge "
        "where the product leaves the picture the picture model would have to make the product "
        "up. Code drew the scene as before, starting from it.{whole} To keep the real product, "
        "name a picture that shows the whole product in photo_this_way, or start the shot from "
        "picture {photo} as it is (use_shop_photo, library_item {photo}, method crop)."
    )
    assert CUT_OFF_PAINT == (
        "Nothing was drawn or charged. Library item {number} {why}, so it can't be {way}: "
        "beside an edge where the product leaves the picture the picture model would have to "
        "make the product up.{whole} Picture {number} can start the shot as it is: use_shop_photo "
        "with method crop."
    )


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
