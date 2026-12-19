"""Approved guidance for fixing a named product part in an owner's picture."""

from agents import look_check
from agents.scene_agent.draw_starting_picture import BARE_FIRST_FACT


def test_the_owner_part_fix_choices_are_told_with_their_reasons() -> None:
    assert look_check.FIX_FACTS == (
        '"fix only the product": for a tiny product, code redraws just the small square around the '
        "product. It can change the product's shape, parts and colour. It cannot change its size "
        'or where it sits. Everything else in the picture stays. "fix the named part" (with '
        "part and what): fix_product_part redraws only the part of the product you name, from "
        "the shot's own shop photo (or the owner's photo, or the library photo you name in "
        "photo), and keeps everything else in the picture: the people, the place, the light "
        'and the product\'s place, size and angle. "draw the picture again": '
        "the whole picture is drawn new. Use it first when the product is in the wrong place or "
        "used the wrong way, and when the size is wrong or something else in the picture must "
        "change. A picture from draw_scene_picture is drawn new in one step; a picture from "
        "draw_product_shots is drawn new from its one shop photo. "
        '"I draw it myself": code draws nothing and you '
        f"draw the scene's starting picture with the tool you choose. {BARE_FIRST_FACT}"
    )
    assert look_check.PART_BOX == (
        "The one wrong part of the product, in a few words, as the picture shows it (for example "
        '"the strap behind the ear"). When the whole product is another product, the whole '
        "product. "
        "The picture model reads only this short name beside the cut and the one photo: it cannot "
        "see library numbers."
    )
    assert look_check.WHAT_BOX == (
        'What must be true of that part, as the real product has it (for example "two blue button '
        'marks and no logo").'
    )
    assert look_check.PHOTO_BOX == (
        "Leave null to redraw the part from the shop photo the shot was drawn from. A library "
        "number here redraws it from that photo instead, and the shot is checked against that "
        "photo from then on. The photo shows the product from the same side as the picture; "
        "a graphic with printed words gets its words copied."
    )
    assert look_check.PART_BLANK == "Give part: the name of the product part that looks wrong."
    assert look_check.WHAT_BLANK == "Give what: what must be true of that part."


def test_the_part_fix_explains_when_the_shot_should_change() -> None:
    assert look_check.PART_NO_PHOTO == (
        "No real photo was found showing that part from this side, so the picture model would "
        "make it up. Nothing was drawn or charged for a drawing. Change the shot with edit_scene "
        "to keep that part out of view: turn the product, frame closer on another part, or put "
        "something in front of it. In your reply, tell the owner why the shot changed."
    )
    assert look_check.PART_STILL_FLAGGED == (
        "The check still failed the repaired picture on the product. Repeating the same fix mostly "
        "repeats the fault. Change the shot in edit_scene to show a photographed view, show the "
        "product smaller or for less time, or tell the moment without it. To film the best picture "
        "so far when proof is required, give check_wrong_proof on film naming the library photo "
        "that proves the check wrong, and why."
    )


def test_the_part_fix_names_what_was_kept_or_why_the_scene_still_waits() -> None:
    assert (
        look_check.PART_TINY
        == 'This product is tiny. Choose "fix only the product" to fix its look.'
    )
    assert look_check.PART_REAL == (
        "This starting picture does not show a drawn product. Choose a real picture that shows "
        'the product as it should appear, or choose "draw the picture again" when the scene needs '
        "a new picture."
    )
    assert look_check.PART_WAIT == (
        "The starting picture for scene {scene} stays as it is. {why} The scene still waits: "
        "answer check_product_look again with the fix that fits."
    )
    assert look_check.PART_PICK_UNAVAILABLE == (
        "The photo check could not answer which real photo shows the part."
    )
    assert look_check.PART_INCOMPLETE == (
        "The part fix could not finish. The scene's starting picture stays as it is."
    )
    assert look_check.PART_STALE == (
        "The shot, its starting picture or the owner's request changed during the part fix."
    )
    assert look_check.PART_KEPT == (
        "Fixed the named part in scene {scene}: starting picture {picture}. The {way} fix copied "
        "library photo {photo} ({source}). The check on the new picture: {ruling}."
    )
    assert look_check.PART_PHOTO_OWNER == "attached by the owner"
    assert look_check.PART_PHOTO_PICKED == "picked from the shop's photos"
    assert look_check.PART_PHOTO_NAMED == "named by the Producer"
    assert look_check.PART_PHOTO_SHOT == "saved as the shot's photo"
    assert look_check.PART_WHOLE == "whole-picture"
    assert look_check.PART_ZOOM == "zoomed-crop"
    assert look_check.PART_CHECK_PHOTO == "The real photo used to fix the named part."
    assert look_check.PART_SHOWN == "Starting picture {picture}, after fixing the named part"


def test_the_producer_part_fix_words_match_the_agreed_order() -> None:
    from jobs.picture_rules import PART_FIX_ORDER

    assert PART_FIX_ORDER == (
        "When the product is in the wrong place or used the wrong way, fix that first by drawing "
        "the shot again by a more exact way. If the place and use are right and a part looks wrong "
        "in a drawn product that is not tiny, use fix_product_part. It copies that part from one "
        "real photo and keeps everything else. A tiny product keeps its own automatic redraw."
    )
    assert look_check.CHECK_PART_HELP == (
        "Fix a named part of the product in a scene's current drawn starting picture. Use it "
        f"when the product is in the right place and use, but a part looks wrong. "
        f"{look_check.PART_FIX_FACT}"
    )
    assert look_check.PART_FIX_FACT == (
        "fix_product_part redraws only the part of the product you name, from the shot's own shop "
        "photo (or the owner's photo, or the library photo you name in photo), and keeps "
        "everything else in the picture: the people, the place, the light and the product's "
        "place, size and angle. It works on a picture whose product the picture model drew; "
        "a kept shop photo or a pasted real product already holds the real pixels."
    )
    assert look_check.CHECK_PART_NO_PHOTO == (
        "No real photo was found showing that part from this side, so the picture model would "
        "make it up. Nothing was drawn or charged for a drawing. Change the shot with edit_scene "
        "to keep that part out of view: turn the product, frame closer on another part, or put "
        "something in front of it."
    )
    assert look_check.CHECK_PART_REAL == (
        "This starting picture does not show a drawn product. Keep a real picture that shows "
        "the product as it should appear, or draw the shot again when it needs a new picture."
    )
    assert look_check.CHECK_PART_TINY == (
        "This product is tiny. Its own product redraw already runs when a new drawing fails the "
        "product check. Change the shot or draw it again by a more exact way when needed."
    )
