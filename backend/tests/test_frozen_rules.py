"""Rules shared by more than one prompt, pinned at each module that uses them."""

import pytest

from jobs import hand_front, watcher
from jobs.photos import PICK_INSTRUCTIONS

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
        "as photographed can be shown in a new situation, such as in a hand or on a table."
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


# Julian approved keeping selling pictures across the whole page in #953 on Dec 1, 2026.
# He approved the customer-photo exclusions in #1305 on Dec 6, 2026.
PICKER_KEEP_RULE_AS_APPROVED = """\
Keep every picture the shop uses to sell: the big photo at the top, the gallery and its \
thumbnails, photos in the description, lifestyle and in-use photos, how-to pictures, size \
charts, packaging and pictures of every version the shopper can choose. If the page sells \
two products together, keep the pictures of both. Keep pictures that show what this page \
sells next to other items and label them as a line-up, with where it stands (see target below).

Leave out cards made of words alone and distractions: rows sending the shopper to other \
products, any picture linking to another product's page, ads for something else, the shop logo, \
icons, badges, payment marks, and pictures in pop-ups and sign-up forms. If you're unsure \
whether a photo is a distraction, keep it.

Leave out photos from reviews, customer photos, buyer, creator, social, "shop the look" and \
shoppable sections, even when they show the product. That includes photos next to a buyer's \
name, rating or review."""


def test_the_photo_picker_keeps_selling_pictures_as_approved() -> None:
    assert PICKER_KEEP_RULE_AS_APPROVED in PICK_INSTRUCTIONS


def test_the_hand_fix_request_is_word_for_word() -> None:
    assert hand_front.FIX_PROMPT == (
        "Edit image 1. Change only the hand or hands that hold the product, or are about to "
        "move it or take a piece of it, and the arm of each such hand. Each such hand is "
        "between the camera and the product, already clearly touching it. A hand that reaches "
        "for a product lying on a surface (to lift it, slide it or take a piece of it) comes "
        "in with its forearm from the bottom edge of the frame, the camera's side, not from "
        "behind the product and not from above it; its thumb and fingertips are already "
        "closed on the edge nearest the camera of the product, or of the piece it takes. A "
        "person who faces the camera and holds the product up keeps their arms where they are "
        "and holds it naturally and firmly, fingers and thumbs resting on the product's front "
        "near its edges rather than cut off by it. It is the same person as in image 1: the "
        "same skin, sleeve and cuff. The product's printed words, logo and pictures stay fully "
        "visible. Keep the product exactly as it is in image 1: same place, size and angle, "
        "same colours, same print and words in the same places. Keep everything else exactly "
        "as in image 1. Image 2 is the shop's own photo of the product: the product must stay "
        "exactly like it. Do not alter the product design.\nScene, for the place and who the "
        "person is; where it says how a hand comes in or where it is, the lines above win: "
        "{scene}"
    )
