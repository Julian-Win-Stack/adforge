"""Approved scene agent lifecycle rules, pinned to their wording and behavior."""


def test_picture_fix_ladder_keeps_the_whole_starting_product_in_frame() -> None:
    # #707: Julian removed cropping as a fix. #716 (Nov 18): covering a wrong part with a
    # hand moved the grip onto the wrong spot, so the ladder turns the product instead.
    from agents.scene_agent.lifecycle import LADDER_STEPS

    step = " ".join(LADDER_STEPS[0].split())
    hide = (
        "turn it so a plain side faces the camera, or make a fresh drawing without it; "
        "never cover it with a hand."
    )
    assert "frame it out" not in step
    assert hide in step
    assert "hand" not in step.replace(hide, "")
    assert "keeping the whole product inside the frame" in step
