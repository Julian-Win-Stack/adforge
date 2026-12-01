"""Rules shared by more than one prompt, pinned at each module that uses them."""

import pytest

from jobs import watcher
from jobs.planning import (
    BROLL_ONE_ACTION_INSTRUCTIONS,
    PLAN_INSTRUCTIONS,
)

from .test_frozen_fact_check_rules import FACT_CHECK_VIDEO_WORDS
from .test_frozen_planner_rules import PLANNER_VIDEO_PICTURE, PLANNER_VIDEO_WORDS


@pytest.mark.parametrize(
    "name",
    # The shops and products the video reader was tried on (runs/video-frames-prototype/reader/,
    # CODING_STANDARDS.md).
    [
        "Rare Beauty",
        "blush",
        "applicator",
        "AirPods",
        "Helinox",
        "Levi",
        "Greenies",
        "Lemi",
        "Loop",
    ],
)
def test_the_product_videos_lines_name_no_shop_or_product(name: str) -> None:
    for line in (
        watcher.INSTRUCTIONS,
        watcher.PROBE_INSTRUCTIONS,
        PLANNER_VIDEO_PICTURE,
        PLANNER_VIDEO_WORDS,
        FACT_CHECK_VIDEO_WORDS,
    ):
        assert name.casefold() not in line.casefold()


# #374, approved Nov 4: know-how is fixed in the instructions and tool schema,
# before the agent fills the tool, rather than added after every failed clip.
# #408, approved Nov 6: end pictures from the first try, with the four cases as guidance.
END_PICTURE_NOTE = (
    "Edit the starting picture into an end picture: the clip's last frame, sent to H3 with "
    "the starting picture. Use it, from the first try on, when the clip must end on a result "
    "where the product touched; when a push-in must end on a crop of the real label; when the "
    "clip drifts or ends in the wrong place; or when the action must stop at a set point, such "
    "as a press that stops part way down. These are examples, not a limit. "
    "Each run has six end-picture tries, separate from its six starting-picture tries."
)
END_PICTURE_BOXES = {
    "keep": "Everything else stays exactly as in the starting picture; name what stays. "
    "For a result, the product or hand stays on the spot that changes.",
    "change": "Change only what the clip's last frame must show: the result at the spot "
    "the product touched, the crop of the real label, where the clip ends, or where the "
    "action stops; say what it becomes.",
}


def test_end_picture_guidance_stays_in_the_end_picture_tool() -> None:
    from agents.scene_agent.make_end_picture import MakeEndPicture

    assert " ".join(MakeEndPicture.spec().description.split()) == END_PICTURE_NOTE
    for name, description in END_PICTURE_BOXES.items():
        assert MakeEndPicture.model_fields[name].description == description


def test_the_live_planner_and_scene_agent_allow_camera_movement_beside_the_action() -> None:
    from agents.scene_agent.instructions import INSTRUCTIONS

    for words in (PLAN_INSTRUCTIONS, INSTRUCTIONS):
        assert "The camera never moves" not in words
        assert "never move the camera" not in words
    assert "A camera movement may accompany that action; it does not replace it." in " ".join(
        PLAN_INSTRUCTIONS.split()
    )


def test_planner_keeps_the_label_words_and_the_check_shares_open_and_side() -> None:
    """Ticket #406: each rule reads the same wherever it is told."""
    from agents.scene_agent.instructions import INSTRUCTIONS
    from agents.scene_agent.picture_check import instructions
    from agents.scene_forms import PictureForm, VideoForm
    from jobs.picture_rules import LABEL_RULE, OPEN_RULE, PLAN_OPEN_RULE, SIDE_RULE

    check = instructions(starting=True)
    form = " ".join(str(field.description) for field in PictureForm.model_fields.values())
    assert OPEN_RULE in check
    assert OPEN_RULE in form
    # Ticket #427: the label words are told to the planner, never checked.
    assert LABEL_RULE not in form
    assert LABEL_RULE not in check
    assert LABEL_RULE in PLAN_INSTRUCTIONS
    assert PLAN_OPEN_RULE in PLAN_INSTRUCTIONS
    assert SIDE_RULE in check
    assert SIDE_RULE in form
    assert SIDE_RULE in (VideoForm.model_fields["camera"].description or "")
    assert SIDE_RULE in " ".join(INSTRUCTIONS.split())
    assert SIDE_RULE in " ".join(PLAN_INSTRUCTIONS.split())
    assert SIDE_RULE in BROLL_ONE_ACTION_INSTRUCTIONS
    end = instructions(starting=False)
    assert LABEL_RULE not in end
    assert OPEN_RULE not in end


def test_the_picture_check_does_not_ask_for_the_playbooks_grip_advice() -> None:
    from agents.scene_agent.picture_check import instructions
    from jobs.picture_rules import GRIP_RULE

    assert GRIP_RULE not in instructions(starting=True)
