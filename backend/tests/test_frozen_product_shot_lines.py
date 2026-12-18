"""draw_product_shots' approved sentences (spec #1688 part 16), pinned word for word."""

from agents import one_agent_scenes, product_shots


def test_the_on_product_box_reads_as_approved() -> None:
    assert product_shots.ON_PRODUCT_BOX == (
        "What touches, holds or lies on the product in this shot: a hand holding it, food on it, "
        'wool on its pins, a lid on it; or "nothing". A shot starting from photo_this_way draws '
        "this in the same request. Without that photo, the model redraws a product wrong when "
        "something covers or holds it as it is first drawn, so code draws it bare and whole "
        "first, then adds this in a second step that keeps the product as drawn."
    )
    fields = product_shots.Shot.model_fields
    assert fields["on_product"].description == product_shots.ON_PRODUCT_BOX
    assert fields["on_product"].default == ""
    assert list(fields).index("on_product") == list(fields).index("description") + 1
    assert "on_product" not in product_shots.Redo.model_fields


def test_the_shots_description_box_reads_as_approved() -> None:
    assert product_shots.Shot.model_fields["description"].description == (
        "This shot's own picture: framing, pose, where the product is and how big it is in the "
        "frame. When no photo_this_way shows that moment, describe the product bare and whole, "
        "with hands and people clear of it. What touches, holds or lies on it goes in on_product. "
        "Not what the product looks like."
    )


def test_the_refusals_read_as_approved() -> None:
    assert product_shots.BLANK_ON_PRODUCT.format(scene=2) == (
        "Scene 2's on_product is empty. Write what touches, holds or lies on the product in "
        "this shot, or nothing."
    )
    assert product_shots.ADD_REFUSED.format(scene=3) == (
        "The picture model's safety filter refused to add what scene 3's on_product names. A "
        "redo adds the same on_product again. To add something else, draw the scene again in "
        "shots with a new on_product."
    )
    assert product_shots.NO_WIDE.format(scenes="1, 3") == (
        "No one earlier draw_product_shots call holds scenes 1, 3. Redo only scenes drawn "
        "together, or draw them again with shots."
    )


def test_the_picture_lines_read_as_approved() -> None:
    assert product_shots.BARE_LINE == (
        "The product is bare and whole in this picture: nothing lies on it, no hand touches or "
        "holds it, and every part of it is in clear view."
    )
    assert product_shots.ADD_KEEP_LINE == (
        "Edit image 1. Keep the product exactly as drawn in image 1: the same size, place, "
        "angle, outline, proportions and every detail, redrawn nowhere except where the new "
        "things cover it. Keep the people, clothes, place, light and framing of image 1. Keep "
        "printed or engraved words on the product in view unless the added thing must cover "
        "them."
    )
    assert product_shots.ADD_PHOTO_LINE.format(number=2) == (
        "Image 2: The ad's product, a real photo of it. The product in image 1 already matches "
        "it; keep it so."
    )
    assert product_shots.REDO_CHANGE_LINE.format(change="Lift it.") == (
        "Change: Lift it. Anything that touches or lies on the product is added in a later "
        "step, not here."
    )
    assert product_shots.THEN_EDITED == "--- then, as an edit of that picture ---"


def test_what_the_producer_is_told_reads_as_approved() -> None:
    assert product_shots.TOLD == (
        "Draw an ad's product shots, the shots whose starting picture shows the product, in one "
        "call. Code draws each shot alone at full size from the shop's real product photos, the "
        "cast pictures and your words. When photo_this_way shows the moment, code starts there, "
        "using the pose, placement and scale in that photo and drawing on_product in one request. "
        "Otherwise it draws the product bare and whole, then adds what on_product names to that "
        "picture, keeping the product as drawn. "
        "The picture model redraws a product wrong when something covers it or a hand holds it "
        "as it is first drawn, and when it copies a small drawn copy of it, so no wide guide "
        "picture is sent. People, clothes, room and light stay matched from shot to shot through "
        "people_place_light, written once for all the shots, and the cast pictures. Each "
        "full-size picture is checked and arrives like a drawn picture, ready to film. Shots in "
        "different places can be listed together, each with its place in its own description. A "
        "shot that does not show the product is drawn with draw_scene_picture. A bad shot is "
        "redone alone with redo in place of shots: code draws only that shot again, with your "
        "change; the other shots stay as they are. "
        f"{one_agent_scenes.MATCH_FACT} {one_agent_scenes.LOOK_FACT} "
        "When a scene's plan names in photo_this_way a real picture that shows the whole product, "
        "code keeps that picture and draws the scene around it. To draw the shot new instead, "
        "change the scene's plan first (edit_scene)."
    )
    assert product_shots.STARTED.format(scenes="1, 2") == (
        "Started scenes 1, 2. Each starting picture is drawn alone at full size from the real "
        "photos with the product bare, then what touches it is added, checked, and arrives on "
        "its own."
    )


def test_the_first_shot_match_line_reads_as_approved() -> None:
    assert product_shots.MATCH_LINE.format(number=4) == (
        "Image 4: an earlier shot of this same ad. Match its table, background props, cloth, "
        "loose things and light only. The product comes from the shop's real photos and the "
        "written look, not from this picture."
    )
    assert (product_shots.MATCH_LOOK_SECONDS, product_shots.MATCH_WAIT_SECONDS) == (3, 420)
