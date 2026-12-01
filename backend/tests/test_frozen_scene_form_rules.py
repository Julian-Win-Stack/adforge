"""Approved scene picture and video forms, pinned to their wording and behavior."""


def test_only_small_products_must_show_whole_in_the_starting_picture() -> None:
    """#716 (Nov 18): shrinking a sheet on a bed to fit the frame stretched the arms."""
    from agents.scene_forms import WHOLE_PRODUCT_RULE

    assert WHOLE_PRODUCT_RULE.startswith("A product small enough to show whole up close")
    assert (
        "A big product spread out in the scene (a sheet on a bed, a rug on a floor): the frame "
        "may cut it, and the clip never moves into the cut-off part." in WHOLE_PRODUCT_RULE
    )


def test_the_picture_form_hides_unclear_printed_words_by_turning_never_by_a_hand() -> None:
    """#716 (Nov 18): a hand placed over printed words made unnatural grips."""
    from agents.scene_forms import PictureForm

    pose = " ".join((PictureForm.model_fields["pose"].description or "").split())
    words = (
        "words the photos don't show clearly by turning the plain side to the camera; never "
        "place a hand over them. A natural grip that happens to cover part of a label is fine."
    )
    assert words in pose
    assert "hand over" not in pose.replace(words, "")
