"""Approved model choices, pinned to their wording and behavior."""

import pytest

from gateway.catalog import (
    MODEL_FOR_PURPOSE,
    PRODUCER_MODEL,
    SCENE_PICTURE_VISION_MODEL,
)
from jobs import hand_front

# Julian, Nov 25 2026: every gpt-6.1-sol job moves to gpt-6.2-sol, with no comparison test
# (Oct 29 2026 19:12 every gpt-5.6-sol job had moved to gpt-6.1-sol the same way).
MOVED_TO_6_2_SOL = (
    "eval_judge_P1",
    "eval_judge_P4",
    "eval_judge_A11",
    "eval_judge_C5",
    "eval_judge_C6",
    "eval_judge_C7",
    "eval_judge_C8",
    "eval_judge_C9",
    "eval_judge_C10",
    "eval_judge_C13",
    "eval_judge_C14",
    "eval_judge_N1",
    "pick_photos",
    "note_face",
    "label_photo",
    "pick_side_photos",
    "check_scene_cohesion",
    "shorten_line",
    "check_cut_out",
    "pick_cut_out_helpers",
    "check_made_picture",
    "check_part_picture",
    "plan_before_picture",
    "check_face_swap",
    "check_starting_picture",
    "fix_scene",
    "scene_agent",
    "scene_picture_check",
    "check_clip_motion",
    "check_clip_pass_through",
    "check_clip_product",
    "check_clip_references",
)


@pytest.mark.parametrize("purpose", MOVED_TO_6_2_SOL)
def test_each_job_that_was_on_gpt_6_1_sol_runs_on_gpt_6_2_sol(purpose: str) -> None:
    assert MODEL_FOR_PURPOSE[purpose] == "gpt-6.2-sol"


def test_the_producer_runs_on_claude_opus_5_5() -> None:
    # Julian, Dec 6 2026, #1295: choose Opus for the Producer after comparing its ads.
    assert MODEL_FOR_PURPOSE["produce"] == "claude-opus-5-5"


def test_no_job_runs_on_gpt_5_6_sol() -> None:
    assert "gpt-5.6-sol" not in MODEL_FOR_PURPOSE.values()


def test_no_job_runs_on_gpt_6_1_sol() -> None:
    assert "gpt-6.1-sol" not in MODEL_FOR_PURPOSE.values()
    assert "gpt-6.1-sol" not in (PRODUCER_MODEL, SCENE_PICTURE_VISION_MODEL)


def test_the_naming_instructions_for_what_lies_on_the_product_are_word_for_word() -> None:
    assert hand_front.NAME_INSTRUCTIONS == (
        "Image 1 is the shop's own photo of our product. Everything that is part of the product "
        "in that photo is the product: every piece, part, tool, lid, box and bag of the set, all "
        "of it. Image 2 is a picture 540 pixels wide and 960 tall that shows our product in a "
        "scene. Find our product in image 2. Then list only OTHER things, not part of the "
        "product, that lie on our product or are held in front of it and hide part of it: hands "
        "and fingers included, and things like wool, food, a cup or a cloth. Never list the "
        'product or any piece of it, and never its print. Answer only JSON: {"product_box": '
        '[x0, y0, x1, y1], "on_product": [{"name": "a short plain noun a segmentation '
        'model understands, like hand or green wool", "box": [x0, y0, x1, y1]}]} with boxes '
        "in image-2 pixels. Use an empty list when nothing lies on or in front of the product."
    )
