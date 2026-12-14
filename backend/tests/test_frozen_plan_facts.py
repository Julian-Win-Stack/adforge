"""The facts the Producer reads where it plans and draws a product shot, pinned to the wording
of spec #1688 part 5.3, and the plan boxes that read them (part 5.1)."""

from jobs.plan_form import (
    PHOTO_DETAIL_FACT,
    PRODUCT_MOTION_FACT,
    REAL_PRODUCT_FACT,
    SHOTS_FROM_PHOTOS,
    ProductShotChoices,
)

SHOTS_FROM_PHOTOS_AS_DECIDED = (
    "How product shots are made here: the shop's real product can appear only the way a listed "
    "shop photo shows it (that side, that state), and in that view it can be moved, sized, "
    "tilted, held, handed over, have things lie on it or stand beside it; any other look is "
    "drawn by the picture model, which gets the product's details wrong. So write each shot "
    "that shows the product around one of those photo views. An action that would change how "
    "the product itself looks (opening or closing it, taking a piece out, cutting it, turning "
    "it to a side no photo shows) is written so the product still looks as photographed: the "
    "extra thing is drawn beside it (the full real box with a drawn slice in a hand, the real "
    "bag with a drawn piece), or the change happens out of frame or between shots. When the "
    "shop owner asks for something no photo shows, first find the shot that gives them what "
    "they asked for with the product as photographed, and say in one line what you did; when "
    "no such shot exists, their words win and that shot is drawn. The shop's product is also "
    "what is inside its package and how it looks served, when a shop photo shows that (the "
    "food itself, the food on a plate): such a photo's real product is pasted as it is, the "
    "same way, so a shot of the food without its package names that photo."
)

PRODUCT_MOTION_FACT_AS_DECIDED = (
    "Measured with the video model: a still product whose clip's last frame was pinned to a "
    "picture made from the shop's real product held in 14 of 16 clips; an unpinned clip of a "
    "small pendant kept it in 0 of 2; a card swung by a hand lost its letters mid-clip even "
    "with an end picture. A clip where a hand moves a big real product is not measured yet."
)

REAL_PRODUCT_FACT_AS_DECIDED = (
    "A drawn product is close to the real one and never the same, and shop owners notice; a "
    "shop photo is the real product. Only the product's solid main part is taken from a photo "
    "(a pendant without its chain, a bottle without the hand holding it); the person, the "
    "hands, the pose, the place, the light and any chain, cord or strap are drawn new around "
    "it. So the photo's pose, chain length and who wears or holds it do not matter (the "
    "product keeps the photo's angle, light and reflections, so a straight-on photo in plain "
    "light suits a shot on a person): a photo's real product fits any shot that sees the "
    "product's main part from the same side as the photo does, people and hands included: "
    "resting, worn, held, handed over or in use, a hand gripping it at its edges, laid at any "
    "size and place in the frame, turned in the picture's plane, or bigger than the frame so "
    "only part of a big product shows. No shop photo needs to show the shot itself: code cuts "
    "the product out and the picture model draws the rest. Any other side of the product is "
    "drawn by the picture model, which gets small details wrong. "
    f"{PRODUCT_MOTION_FACT_AS_DECIDED} {PHOTO_DETAIL_FACT} "
    "Things may lie on a pasted product or be held in front of it (wool on a carder's pins, "
    "food on a board, a hand): code pastes the real product only where it is still seen and "
    "keeps them as drawn, so something covering part of it is no reason to draw it. "
    f"{SHOTS_FROM_PHOTOS_AS_DECIDED}"
)


def test_the_three_facts_read_as_decided() -> None:
    assert SHOTS_FROM_PHOTOS == SHOTS_FROM_PHOTOS_AS_DECIDED
    assert PRODUCT_MOTION_FACT == PRODUCT_MOTION_FACT_AS_DECIDED
    assert REAL_PRODUCT_FACT == REAL_PRODUCT_FACT_AS_DECIDED


def test_the_photo_box_and_the_draw_reason_box_read_as_decided() -> None:
    boxes = ProductShotChoices.model_fields
    assert boxes["photo_showing_shot"].description == (
        "For every shot that shows the product, people and hands or not: the library number of "
        "the shop photo whose real product goes into it (made with use_shop_photo and "
        "real_product_in_scene; a plain photo in a shot with no people may start it as "
        'start_photo), or "none" with draw_reason. '
        f"{REAL_PRODUCT_FACT_AS_DECIDED} A plain shop photo shown as it is looks like a catalogue "
        "page, so code keeps the real product and draws the place and light of product_setting "
        "around it."
    )
    assert boxes["draw_reason"].description == (
        'When photo_showing_shot is "none": why this shot is drawn rather than holding the '
        "shop's real product. For a product shot with no people: also when photo_showing_shot "
        "names a photo and start_photo is null, why this shot is drawn anyway. "
        f"{PHOTO_DETAIL_FACT}"
    )


def test_the_photo_box_is_required_in_the_form_the_model_reads() -> None:
    schema = ProductShotChoices.model_json_schema()
    assert "photo_showing_shot" in schema["required"]
    assert ProductShotChoices.model_validate({}).photo_showing_shot is None
