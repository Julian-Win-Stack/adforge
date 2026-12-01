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


# #371, approved Nov 4: short negatives may support a positive description, and
# counted action beats are distinct from spoken numbers and clock times.
VIDEO_FORM_NEGATIVES = (
    "Describe what should happen in the video form; a short 'no X' may back it up."
)
VIDEO_FORM_COUNTED_BEATS = (
    "Keep spoken-style numbers and clock times out of the action description; "
    "a counted action beat, such as after the third bounce, is allowed."
)


def test_the_scene_agent_allows_supporting_negatives_and_counted_action_beats() -> None:
    from agents.scene_agent.instructions import INSTRUCTIONS
    from agents.scene_forms import VideoForm

    assert VIDEO_FORM_NEGATIVES in " ".join(INSTRUCTIONS.split())
    assert VIDEO_FORM_COUNTED_BEATS in " ".join((VideoForm.__doc__ or "").split())
    assert "code refuses not" not in INSTRUCTIONS
    assert "no lists of what must not happen" not in (VideoForm.__doc__ or "")


# #374, approved Nov 4: know-how is fixed in the instructions and tool schema,
# before the agent fills the tool, rather than added after every failed clip.
# #408, approved Nov 6: end pictures from the first try, with the four cases as guidance.
END_PICTURE_POINTER = (
    "make_end_picture makes the clip's last frame from the starting picture, from the first "
    "try on: for a result where the product touched, a push-in ending on a crop of the real "
    "label, a clip that drifts or ends in the wrong place, or an action that must stop at a "
    "set point. These are examples, not a limit; follow its notes."
)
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
END_PICTURE_FILM_BOXES = {
    "beats": "With an end picture, the hand keeps working at the changing spot, finish the "
    "change at an early counted beat, and say what happens after.",
    "shows_up_later": "With an end picture, describe the result as a finished state, backed "
    "by a short 'no X', rather than a gradual quality.",
    "after_last_word": "With an end picture, end in the pose the end picture shows.",
}


def test_end_picture_guidance_stays_in_the_instructions_and_tool_boxes() -> None:
    from agents.scene_agent.instructions import INSTRUCTIONS
    from agents.scene_agent.make_end_picture import MakeEndPicture
    from agents.scene_forms import VideoForm

    assert END_PICTURE_POINTER in " ".join(INSTRUCTIONS.split())
    assert " ".join(MakeEndPicture.spec().description.split()) == END_PICTURE_NOTE
    for name, description in END_PICTURE_BOXES.items():
        assert MakeEndPicture.model_fields[name].description == description
    for name, description in END_PICTURE_FILM_BOXES.items():
        assert description in (VideoForm.model_fields[name].description or "")


def test_the_live_planner_and_scene_agent_allow_camera_movement_beside_the_action() -> None:
    from agents.scene_agent.instructions import INSTRUCTIONS

    for words in (PLAN_INSTRUCTIONS, INSTRUCTIONS):
        assert "The camera never moves" not in words
        assert "never move the camera" not in words
    assert "A camera movement may accompany that action; it does not replace it." in " ".join(
        PLAN_INSTRUCTIONS.split()
    )


def test_planner_and_picture_form_share_the_label_words_and_the_check_shares_open_and_side() -> (
    None
):
    """Ticket #406: each rule reads the same wherever it is told."""
    from agents.scene_agent.instructions import INSTRUCTIONS
    from agents.scene_agent.picture_check import instructions
    from agents.scene_forms import PictureForm, VideoForm
    from jobs.picture_rules import LABEL_RULE, OPEN_RULE, PLAN_OPEN_RULE, SIDE_RULE

    check = instructions(starting=True)
    form = " ".join(str(field.description) for field in PictureForm.model_fields.values())
    assert OPEN_RULE in check
    for rule in (LABEL_RULE, OPEN_RULE):
        assert rule in form
    # Ticket #427: the label words are told to the planner and the form, never checked.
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


def test_the_picture_form_asks_for_a_natural_grip_and_the_check_does_not() -> None:
    """Round 12: 13 of 19 hold-to-lens starting pictures pinched the product by a fingertip
    or an edge to keep the label clear. Julian (Nov 8): the drawer asks for a natural grip
    that fits the product's size; no new check question."""
    from agents.scene_agent.picture_check import instructions
    from agents.scene_forms import PictureForm
    from jobs.picture_rules import GRIP_RULE

    pose = " ".join((PictureForm.model_fields["pose"].description or "").split())
    assert GRIP_RULE in pose
    assert GRIP_RULE not in instructions(starting=True)
    # #716: a bulky product balanced on an open palm looked staged.
    assert "sits in the whole hand" not in pose
    assert "a big one is gripped in the whole hand, fingers wrapped around its side." in pose
