"""Approved photo picker and label rules, pinned to their wording and behavior."""

import pytest

from agents.one_agent_pictures import CUT_OFF_PAINT
from agents.one_agent_scenes import CUT_NOT_LAID
from agents.scene_agent.small_in_frame import CUT_FILM_FACT, line
from jobs import photos
from jobs.models import Job
from jobs.photos import LABEL_INSTRUCTIONS, PICK_INSTRUCTIONS, PickedPhotos
from jobs.product_edges import LIST_FACT
from jobs.real_pictures import CUT_SHOT


def test_the_second_product_flag_rules_match_the_agreed_text() -> None:
    from agents.scene_agent import product_flags

    ways = (
        "Two ways on: 1. change the shot in the plan with edit_scene: a view a real picture "
        "shows, the product smaller or shorter on screen, or the moment told without the "
        "product; 2. film the best picture so far, with check_wrong_proof on film naming "
        "the library photo that proves the check wrong, and why. Ways that keep the shop's "
        "real pixels stay open: use_shop_photo with crop, extend or draw_around, and the "
        "real product pasted into a scene (real_product_in_scene)."
    )
    assert product_flags.TWO_WAYS == ways
    assert product_flags.SECOND_FLAG_FACT == (
        "This shot's pictures have now been failed on the product {count} times since its "
        "plan last changed. A new drawing, a drawing started from a photo or an edit that "
        "has the picture model draw the product for this shot again is refused before "
        "anything is paid."
        f" {ways}"
    )
    assert product_flags.REFUSAL == (
        "Not drawn, nothing was charged. This shot's pictures were failed on the product "
        "{count} times since its plan last changed, and another drawing mostly repeats the "
        "fault."
        f" {ways}"
    )
    assert product_flags.PROOF_BLANK == (
        "Not filmed, nothing was charged. Starting picture {picture} was failed on the "
        "product, and this shot's pictures were failed on the product {count} times. To "
        "film it, give check_wrong_proof: the library photo that proves the check wrong, "
        "and why."
    )
    assert product_flags.PROOF_BOX == (
        "Only to film a picture the check failed on the product when this shot's pictures "
        "were failed on the product twice since its plan last changed: which library photo "
        "proves the check wrong, and why."
    )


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


def test_customer_numbers_only_supply_the_customer_photo_run() -> None:
    shop = "https://shop.example/products/mug"
    gallery = "https://shop.example/gallery.png"
    review = "https://cdn.airreviews.io/cdn/image/submitReview/one.webp"
    shop_review = "https://shop.example/review.png"
    review_copy = "https://shop.example/review-elsewhere.png"
    urls = [gallery, review, shop_review, review_copy, "blob:an-inline-photo"]
    marks = {
        "imgs": [
            {
                "n": index,
                "src": url,
                "href": {
                    3: "https://shop.example/review/12/photo-viewer",
                    4: "/products/another",
                }.get(index, ""),
            }
            for index, url in enumerate(urls, 1)
        ]
    }
    answer = PickedPhotos.model_validate(
        {
            "product": "Mug",
            "gallery_images": [1, 3],
            "more_images": [2, 4],
            "notes": "",
            "face_images": [],
            "page_blocked": False,
            "customer_images": [4, 3, 2, 20, 2, 5],
        }
    )
    gallery_links, excluded = photos.picked_links(answer, marks, [shop_review])
    assert [link.url for link in gallery_links] == [gallery]
    assert photos.same_key(shop_review) in excluded
    assert photos.picked_customer_links(answer, marks, page_url=shop) == (
        review,
        shop_review,
        urls[4],
    )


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
        "For a shot that shows the product: the library number of the ONE real photo this shot "
        "is drawn from, a shop photo or a customer's photo. The picture model draws only what "
        "that photo shows of the product, so pick the photo that shows the product from the "
        "side the shot's camera sees, whatever the person in it is doing, with the product's "
        "own shape as the shot needs it (bent, folded or opened only when the shot shows it "
        "so): the one that shows the most of what the camera will see, with the product largest "
        "and sharpest. When no photo shows that side, turn the camera or change the action to a "
        "side a photo shows. With use_shop_photo's method draw_around the shop photo stays in "
        'the frame and only the scene around it is drawn. "none" only when no photo shows the '
        "product at all. Null for a shot that does not show the product."
    )


def test_the_photo_side_matches_the_agreed_text() -> None:
    from jobs.library_items import PICTURE_SIDE

    assert PICTURE_SIDE == "Side {side}."


def test_the_one_photo_facts_match_the_agreed_text() -> None:
    from jobs.picture_rules import ONE_PHOTO_FACT, ONE_PHOTO_PLAN_FACT

    base = (
        "The picture model copies the product from the one photo it is given and mixes "
        "photos when given several, so every product shot it draws is drawn from ONE real "
        "photo, and only that product photo is sent. It can change the person, the "
        "pose, the place and the distance, but it draws only what that photo shows of the "
        "product: a side the photo does not show gets made up. A graphic with printed "
        "words gets its words copied."
    )
    assert ONE_PHOTO_FACT == base
    assert ONE_PHOTO_PLAN_FACT == (
        f"{base} So plan each product shot around one real picture's side: the shot's camera "
        "sees the product from a side a picture above shows (its Side), and that picture's "
        "number goes in the shot's photo_this_way. What the person in that picture does, "
        "who they are and where they are does not matter: the picture model changes those. "
        "The product's own shape is copied as photographed (bent, folded, opened), so pick "
        "a picture where its shape is what the shot needs. Among the pictures that show that "
        "side, pick the one that shows the most of what the shot's camera will see, with the "
        "product largest and sharpest in it. When no picture shows the side a shot needs, "
        "turning the camera or changing the action to a side a picture shows keeps the "
        "product right."
    )
