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


def test_the_draw_tool_keeps_product_reference_requirements() -> None:
    from agents.one_agent_scenes import DrawScenePicture
    from jobs.picture_rules import OPEN_RULE

    assert OPEN_RULE in DrawScenePicture.spec().description


def test_both_scene_tools_tell_the_side_fact() -> None:
    from agents.one_agent_filming import FilmScene
    from agents.one_agent_scenes import DrawScenePicture

    side_fact = (
        "The model invents any side or part of the product that no photo shows (a back, an "
        "inside, a clasp, an open state), so keep a photographed side to the camera. The product "
        "as photographed can be shown in a new situation, such as in a hand, on a table or lying "
        "in a parcel the giver wrapped."
    )
    for tool in (DrawScenePicture, FilmScene):
        description = tool.spec().description
        assert side_fact in description
        assert "Never show a side or part no photo shows" not in description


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
