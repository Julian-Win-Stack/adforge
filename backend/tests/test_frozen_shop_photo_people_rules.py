"""Pin the shop-photo person labels and plan wording."""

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
        "Kept as a shot (use_shop_photo, or a plan photo that code keeps) it shows that person, "
        "who will not look like this ad's own cast in the other shots. Drawing the shot from that "
        "same picture (draw_product_shots with its number in photo_this_way) keeps the product as "
        "photographed and shows the ad's own person. In an ad with no cast of its own, keeping it "
        "is fine."
    )
