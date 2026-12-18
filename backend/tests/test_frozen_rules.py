"""Rules shared by more than one prompt, pinned at each module that uses them."""

import pytest

from jobs import watcher
from jobs.photos import PICK_INSTRUCTIONS

from .test_frozen_fact_check_rules import FACT_CHECK_VIDEO_WORDS


def test_the_real_picture_list_heading_matches_the_agreed_text() -> None:
    from jobs.real_pictures import LIST_HEADING

    assert LIST_HEADING == "Real pictures of this product, by library number:"


def test_a_failed_screen_verdict_is_told_on_the_library_line_as_a_fact() -> None:
    from jobs.library_items import not_for_on_screen_use
    from jobs.on_screen_check import FAILS, PASSES

    assert not_for_on_screen_use(FAILS, "A snapshot.") == " The on-screen check said: A snapshot."
    assert not_for_on_screen_use(PASSES, "A clear shop photo.") == ""
    assert not_for_on_screen_use("", "") == ""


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


def test_the_unseen_state_fact_matches_the_approved_words() -> None:
    from jobs.picture_rules import UNSEEN_STATE_FACT

    assert UNSEEN_STATE_FACT == (
        "The picture model and the video model know this product only from the pictures they are "
        "given. A part or state of the product that none of those pictures shows is invented by "
        "the model, and describing it in words does not make it right. Two invented examples: a "
        "jar shown with its lid off when no photo shows the jar open, and a watch turned over when "
        "no photo shows its back. The product as the photos show it can go into any new situation, "
        "such as in a hand, on a table or worn."
    )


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


def test_graphic_cuts_ask_for_only_the_real_photos_and_their_bounds() -> None:
    from jobs.graphic_cuts import INSTRUCTIONS

    assert INSTRUCTIONS == (
        "This is one picture from a shop's product page. Such pictures are often graphics: one "
        "or more real photographs laid out with words, logos, badges, drawn icons or plain colour "
        "panels, or several photographs joined in a grid. Find every real photograph in it that "
        "shows the product worn, held or used by a person, or the product in a real place. For "
        "each one give the largest rectangle that holds only that photograph: no words, no "
        "logos, no badges, no icons, no border and no part of another photograph. If words or a "
        "badge lie on top of a photograph, give the largest rectangle of it that is free of them "
        "and still shows the product. A drawing of the product or the product cut out on a plain "
        "panel is not a photograph to list. Give each rectangle as x0, y0, x1, y1 in percent of "
        "the picture's width and height, measured from the top left corner. If there is no such "
        "photograph, give an empty list."
    )
