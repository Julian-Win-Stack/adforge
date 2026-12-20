"""The approved words when an automatic choice uses a customer's photo (#1950)."""

from agents.look_check import PART_PHOTO_CUSTOMER
from agents.scene_agent.shot_photo import CUSTOMER_SWAP_LINE
from agents.scene_agent.shot_side_after_draw import CUSTOMER_REDRAW_LINE, GUESSED_CUSTOMER_LINE
from jobs import tiny_product


def test_a_customer_photo_used_for_a_shot_is_named_as_the_source() -> None:
    assert CUSTOMER_SWAP_LINE.format(scene=1, first=2, pixels=100, photo=3, more=150) == (
        "Scene 1: in library photo 2 what this shot shows is only 100 pixels across, too few "
        "for its print and small parts to be copied. Library photo 3 is a customer's photo "
        "showing it from the same side at 150 pixels, so the shot was drawn from photo 3; "
        "that is now this shot's photo. To draw it from photo 2 after all, name 2 in a redo."
    )
    assert CUSTOMER_REDRAW_LINE.format(scene=1, side="back", first=2, label="front", photo=3) == (
        "Scene 1: the first drawing came out seen from the back, and library photo 2 shows "
        "the front. It was drawn again from library photo 3, a customer's photo that shows "
        "the back; that is now this shot's photo."
    )
    assert GUESSED_CUSTOMER_LINE.format(first=2) == (
        "What only library photo 2, a customer's photo, shows is guessed in this picture, "
        "not copied. To show it as it really is, use "
        "draw_product_shots with photo_this_way set to 2. You can also keep this picture "
        "and make a different part the point of the shot."
    )
    assert PART_PHOTO_CUSTOMER == "a customer's photo picked for the fix"


def test_the_size_source_names_a_customer_photo_and_preserves_a_rough_measure() -> None:
    assert tiny_product.CUSTOMER_WORN_SIZE_LINE.format(mm=12) == (
        "Size in the picture: this product is about 12 mm at its longest, read from a "
        "customer's photo of it worn (the page gives no size)."
    )
    assert tiny_product.CUSTOMER_ROUGH_SIZE_LINE.format(mm=12) == (
        "Size in the picture: this product is about 12 mm at its longest, measured roughly "
        "against a person or a thing beside the product in a customer's photo "
        "(the page gives no size)."
    )
    assert tiny_product.CUSTOMER_ROUGH_SIZE_NOTE == (
        "The product's size was measured roughly against a person or a thing beside the "
        "product in a customer's photo (the page gives no size)."
    )
