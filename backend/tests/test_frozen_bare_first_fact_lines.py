"""The bare-first fact and the sentences around it (spec #1688 part 18), pinned word for
word."""

from agents import look_check, one_agent_pictures, one_agent_scenes
from agents.scene_agent import draw_starting_picture, silent

FACT = (
    "The picture model redraws a product wrong when something covers it or a hand holds it as "
    "it is first drawn. draw_product_shots draws the product bare and whole first and adds what "
    "touches it in a second step, so the product keeps the look of the shop's photos. "
    "draw_scene_picture draws the whole picture in one step."
)


def test_the_fact_reads_as_approved_and_is_one_constant() -> None:
    assert draw_starting_picture.BARE_FIRST_FACT == FACT
    # Every place tells the same one constant.
    assert (one_agent_scenes.DrawScenePicture.__doc__ or "").count(FACT) == 1
    assert look_check.FIX_FACTS.count(FACT) == 1


def test_draw_scene_pictures_description_ends_with_the_fact() -> None:
    described = one_agent_scenes.DrawScenePicture.__doc__ or ""
    assert described.endswith(
        f" {FACT} A picture that does not show the product has no product to draw bare first."
    )
    assert described.startswith("Draw a scene's starting picture in the background.")


def test_the_one_step_box_and_its_refusal_read_as_approved() -> None:
    assert one_agent_scenes.ONE_STEP_BOX == (
        "Why this picture is drawn in one step here and not with draw_product_shots, which draws "
        'the product bare first. Write "no product" when this picture does not show the product. '
        "Any reason is taken as written."
    )
    assert one_agent_scenes.ONE_STEP_BLANK == (
        "one_step_because is empty. Write why this picture is drawn in one step and not with "
        'draw_product_shots, or "no product" when it does not show the product.'
    )
    field = one_agent_scenes.DrawScenePicture.model_fields["one_step_because"]
    assert field.description == one_agent_scenes.ONE_STEP_BOX
    assert field.default == ""
    for other in ("EditScenePicture", "UseShopPhoto", "MakeSceneEndPicture"):
        assert "one_step_because" not in getattr(one_agent_pictures, other).model_fields


def test_the_draw_next_fact_reads_as_approved() -> None:
    assert draw_starting_picture.DRAW_NEXT_FACT == f"If you draw this scene's product next: {FACT}"


def test_the_look_checks_third_choice_reads_as_approved() -> None:
    assert look_check.SELF == "I draw it myself"
    assert look_check.FIX_FACTS.endswith(
        '"draw the picture again": the whole picture is drawn new. Use it when the size or the '
        "place is wrong, or when something else in the picture must change. A picture from "
        "draw_scene_picture is drawn new in one step; a picture from draw_product_shots is drawn "
        'new with the product bare first. "I draw it myself": code draws nothing and you draw '
        f"the scene's starting picture with the tool you choose. {FACT}"
    )
    assert look_check.FIX_BLANK == f"fix is blank. Choose one: {look_check.FIX_FACTS}"
    fix = look_check.CheckProductLook.model_json_schema()["properties"]["fix"]
    assert look_check.FIX_FACTS in fix["description"]
    assert look_check.SELF_TOLD.format(scene=3) == (
        "Code drew nothing for scene 3: you chose to draw it yourself. Draw its starting "
        "picture now. A clip filmed from the old starting picture is out of date: film the "
        "scene again once the new pictures are there."
    )


def test_the_look_check_explains_when_the_product_redraw_leaves_the_fault() -> None:
    approved = (
        "A hand that holds the product and anything that lies on it stay in that square, and the "
        "picture model redraws a product wrong when something covers it, so with something on the "
        "product this fix often leaves the fault. Then the product drawn bare first fixes it: "
        '"draw the picture again" for a picture from draw_product_shots, "I draw it myself" with '
        "draw_product_shots for any other picture."
    )
    assert look_check.COVERED_FACT == approved
    assert (
        f'Everything else in the picture stays. {approved} "draw the picture again":'
        in look_check.FIX_FACTS
    )
    assert look_check.FIX_FACTS.count(approved) == 1
    fix = look_check.CheckProductLook.model_json_schema()["properties"]["fix"]
    assert approved in fix["description"]
    assert approved in look_check.FIX_BLANK


def test_the_too_small_photo_sentences_name_no_drawing_tool() -> None:
    assert (one_agent_pictures.UseShopPhoto.__doc__ or "").endswith(
        "A photo below that line can still be a reference for a drawn picture."
    )
    assert "draw a new picture, the shop photo as its reference;" in silent.SHARPEN_CHOICE
    assert "draw_scene_picture" not in silent.SHARPEN_CHOICE


def test_the_tool_names_the_failed_check_reads_are_the_tools_own() -> None:
    assert draw_starting_picture._SHOT_TOOL == one_agent_scenes.PRODUCT_SHOT_TOOL
    assert draw_starting_picture._EDIT_TOOL == one_agent_pictures.EditScenePicture.name
    assert draw_starting_picture._SHOP_PHOTO_TOOL == one_agent_pictures.UseShopPhoto.name
