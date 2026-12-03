"""Rules shared by more than one prompt, pinned at each module that uses them."""

import pytest

from jobs import watcher

from .test_frozen_fact_check_rules import FACT_CHECK_VIDEO_WORDS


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
        FACT_CHECK_VIDEO_WORDS,
    ):
        assert name.casefold() not in line.casefold()


# #374, approved Nov 4: know-how is fixed in the instructions and tool schema,
# before the agent fills the tool, rather than added after every failed clip.
# #947, approved Dec 1: one starting picture by default, with three exceptions.
END_PICTURE_NOTE = (
    "Edit the starting picture into an end picture: the clip's last frame, sent to H3 with "
    "the starting picture. Start from one picture by default. Make an end picture when the "
    "last frame needs to be exact or a prior clip changed shape or drifted near the end. For a "
    "zoom on the product alone that must land on a real detail, crop the real photo instead. "
    "Each run has six end-picture tries, separate from its six starting-picture tries."
)
END_PICTURE_BOXES = {
    "keep": "Everything else stays exactly as in the starting picture; name what stays. "
    "For a result, the product or hand stays on the spot that changes.",
    "change": "Change only what the clip's last frame must show: the result at the spot "
    "the product touched, the exact ending, or the product shape that drifted. Say what "
    "it becomes. Use a real photo crop for a zoom that needs a real detail.",
}


def test_end_picture_guidance_stays_in_the_end_picture_tool() -> None:
    from agents.scene_agent.make_end_picture import MakeEndPicture

    assert " ".join(MakeEndPicture.spec().description.split()) == END_PICTURE_NOTE
    for name, description in END_PICTURE_BOXES.items():
        assert MakeEndPicture.model_fields[name].description == description


def test_the_scene_forms_keep_product_reference_requirements() -> None:
    from agents.one_agent_scenes import DrawScenePicture
    from agents.scene_agent.instructions import INSTRUCTIONS
    from agents.scene_forms import PictureForm, VideoForm
    from jobs.picture_rules import OPEN_RULE, SIDE_RULE

    assert OPEN_RULE in (PictureForm.model_fields["pose"].description or "")
    assert SIDE_RULE in (PictureForm.model_fields["pose"].description or "")
    assert SIDE_RULE in (VideoForm.model_fields["camera"].description or "")
    assert SIDE_RULE in " ".join(INSTRUCTIONS.split())
    assert OPEN_RULE in DrawScenePicture.spec().description
    assert SIDE_RULE in DrawScenePicture.spec().description


def test_a_scene_place_edit_keeps_the_room_and_a_new_place_shows_the_room_alone() -> None:
    from jobs.scenes import SCENE_NEW_PLACE_PROMPT, SCENE_PLACE_EDIT_PROMPT

    assert SCENE_PLACE_EDIT_PROMPT == (
        "Draw this picture again as an upright 9:16 photo, from the same camera and in the same "
        "light, with this one change: {edit} Keep everything else exactly as it is, and add no "
        "text, captions or logos."
    )
    assert SCENE_NEW_PLACE_PROMPT == (
        "An upright 9:16 photo of this place: {place} No person, no hand, and no added text, "
        "captions or logos."
    )


def test_starting_picture_readiness_follows_the_visible_state_and_the_action() -> None:
    from agents.scene_agent.picture_check import STARTING_PICTURE_CONTEXT
    from jobs.picture_rules import OPEN_RULE

    question = " ".join(STARTING_PICTURE_CONTEXT.split())
    assert (
        "A product closed when the action needs it to start open fails. If the action can "
        "start with the product closed, or the scene only shows the problem, it passes."
    ) in question
    assert OPEN_RULE not in question
