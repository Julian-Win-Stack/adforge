"""The Producer is told one on-screen words advice when it writes the plan and the words page."""

from agents import playbooks
from agents.one_agent_guidance import TOOLS
from agents.plan_tools import OneAgentReplannedScene
from agents.plan_words import (
    ADDED_LINES,
    ON_SCREEN_WORDS,
    WORD_SIZES,
    WORDS_ADVICE,
    WORDS_NEED_ROOM,
    room_for_scene,
    room_for_words,
)

OLD_BOX = "Words say what the picture cannot"
OLD_PLAYBOOK = (
    "Say less than the picture.",
    "The facts and price can wait for the end card.",
    "A line about the people or the moment may be your own.",
)


def _box() -> str:
    return OneAgentReplannedScene.model_fields["words_on_screen"].description or ""


def test_the_plan_and_the_words_page_carry_the_same_advice() -> None:
    assert ON_SCREEN_WORDS in TOOLS["write_plan"]
    assert ON_SCREEN_WORDS in TOOLS["write_words_page"]


def test_the_plan_box_points_to_the_advice_and_still_asks_for_room() -> None:
    box = _box()
    assert "on-screen words advice" in box
    assert WORDS_NEED_ROOM in box
    assert OLD_BOX not in box


def test_the_planned_lines_at_the_edit_step_point_to_the_advice() -> None:
    assert "on-screen words advice" in WORDS_ADVICE
    assert OLD_BOX not in WORDS_ADVICE


def test_the_edit_playbook_drops_the_lines_that_went_against_the_advice() -> None:
    edit = playbooks.read("edit")
    assert not [line for line in OLD_PLAYBOOK if line in edit]
    assert "on-screen words advice" in edit


def test_a_plan_with_lines_asks_the_producer_to_name_the_lines_it_added() -> None:
    answer = room_for_words(["Due Friday", "none", "The next night"])
    assert answer.endswith(ADDED_LINES)


def test_a_plan_with_no_lines_says_nothing_about_added_lines() -> None:
    assert room_for_words(["none", "", "No words"]) == ""


def test_one_scene_edit_with_words_does_not_ask_about_the_plan() -> None:
    assert ADDED_LINES not in room_for_scene(2, "The next night")


def test_the_words_page_and_the_editing_tips_give_the_same_sizes() -> None:
    edit = playbooks.read("edit")
    assert WORD_SIZES in TOOLS["write_words_page"]
    for told, holds, row in (
        (
            "the opening line about 96 px",
            "about 17 letters at 96 px",
            "| Opening line | about 96 px | about 17 |",
        ),
        (
            "every other full line about 80 px",
            "20 at 80 px",
            "| Every other full line | about 80 px | about 20 |",
        ),
        (
            "a small label (a time, a place) about 64 px",
            "25 at 64 px",
            "| Small label (a time, a place) | about 64 px | about 25 |",
        ),
    ):
        assert told in WORD_SIZES and holds in WORD_SIZES
        assert row in edit
    assert "nothing under 60 px" in WORD_SIZES and "nothing goes under 60 px" in edit
    assert "115 px" not in edit
