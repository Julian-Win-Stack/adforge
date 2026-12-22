"""Pin the shop-photo person labels and plan wording."""

from agents import product_shots
from jobs import real_pictures
from jobs.photos import LABEL_INSTRUCTIONS
from jobs.watcher import INSTRUCTIONS as WATCH_INSTRUCTIONS


def test_the_exact_person_label_question_and_plan_text() -> None:
    field = (
        'person: "none" when nobody shows, "hands only" when only hands or fingers show, '
        'or "body" when any other part of a person shows, including a face, head, hair, ear, '
        "neck, arm, torso or legs. Hands alone do not count as a body."
    )
    assert field in LABEL_INSTRUCTIONS
    assert field in WATCH_INSTRUCTIONS
    assert real_pictures.SHOWS_SHOP_PERSON == "Shows the shop's own person."
    assert real_pictures.SHOP_PERSON_PLAN_FACT == (
        'A real picture marked "Shows the shop\'s own person" holds whoever the shop photographed. '
        "Kept as a shot (use_shop_photo) it shows that person, "
        "who will not look like this ad's own cast in the other shots. Drawing the shot from that "
        "same picture (draw_product_shots with its number in photo_this_way) keeps the product as "
        "photographed and shows the ad's own person. In an ad with no cast of its own, keeping it "
        "is fine."
    )


def test_shop_person_retention_wording_reads_as_approved() -> None:
    assert (
        real_pictures.SHOP_PERSON_WHY
        == "it shows the shop's own person and this ad has its own cast"
    )
    assert real_pictures.SHOP_PERSON_SHOT.format(number=2, why=real_pictures.SHOP_PERSON_WHY) == (
        "real picture 2 shows the product this way, but it shows the shop's own person and this "
        "ad has its own cast. draw_product_shots draws from it so the picture shows the ad's "
        "person."
    )
    assert real_pictures.SHOP_PERSON_KEPT.format(number=2) == (
        "Library picture 2 shows the shop's own person, who is not this ad's cast. It was kept as "
        "asked. To show the ad's person instead, draw the shot from this same picture: "
        "draw_product_shots with photo_this_way 2."
    )


def test_the_caption_refusals_explain_why_the_photo_was_left_out() -> None:
    assert product_shots.PHOTO_CAPTIONS_UNCHECKED == "Its burned-in words could not be checked."
    assert product_shots.PHOTO_CAPTIONS_ON_PRODUCT == "It has burned-in words over the product."
    assert product_shots.PHOTO_CAPTIONS_NOT_ERASED == "Its burned-in words could not be erased."
    assert product_shots.PHOTO_CAPTION_FAILURE.format(scene=1, photo=2, why="Cause.") == (
        "Scene 1: library photo 2 was left out of the shot. Cause."
    )


def test_the_after_plan_line_says_drawing_draws_new_and_how_to_keep_the_picture() -> None:
    assert real_pictures.KEEP_SHOT.format(number=2) == (
        "real picture 2 shows the product this way and is good enough to keep. Drawing this "
        "scene draws a new picture from it. To keep picture 2 itself and have the scene drawn "
        "around it: use_shop_photo, library_item 2, method draw_around."
    )
