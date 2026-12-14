"""Approved picture check rules, pinned to their wording and behavior."""

import pytest

from gateway.catalog import (
    MODEL_FOR_PURPOSE,
)
from jobs.picture_check import (
    ASKS,
    FAILS_TO_FAIL,
    PICTURES_SHOWN,
    STARTING_PICTURE_CHECK,
)

# A21: the start-picture judge, word for word as tested on 98 pictures Julian graded
# (PARTS_WITH_PHOTO in /mnt/project-files/evals/picture-judge/prompts.py): with the shop photo
# on gpt-6.1-sol, 3 asks failing on 2, it caught 6 of his 10 wrong pictures 5 runs of 5 and
# failed none of 52 good ones (Julian's yes 2026-10-10 23:05, decisions/built-picture-judge.md).
THE_JUDGE_AS_TESTED = """\
You check an AI-drawn photo before it is animated into a video ad. Picture models sometimes \
draw objects that cannot exist, such as a car with headlights on its back, a door hinged on \
both sides, or a hand with six fingers. Find those, and only those.

Work in two steps.
1. Look before you judge. For each main object in the picture (the products, devices, \
furniture and tools, and any hands holding them), write down which side of it faces the \
camera and every part you can see on that side, and where. Describe what is actually drawn, \
not what such an object usually has. Look closely at small parts: lenses, buttons, screens, \
spouts, caps, hinges, handles, fingers.
2. Then judge each object: could a real one of that object, seen from that side, show \
exactly those parts in exactly those places? Compare with how the real object is built: which \
parts sit on which side, and what you could and could not see from one viewpoint at once.

Decide "fail" only when you are sure something is physically impossible: a part on a side \
where the real object can't have it, two sides of one object seen at once, a part fused \
into another, a body part that can't be. Decide "pass" for everything else, including small \
differences in shape, size or proportion, odd but possible poses, blurry or unreadable \
print, dirt or mess, lighting, and anything merely unusual or unlikely.

You may also be shown one shop photo of the product. It tells you what the product is and \
how it is built: which parts it has and where they sit. Use it only for that. Ignore the \
photo's background, setting and anything being done with the product; only the product \
itself matters. Never compare the two pictures: differences in size, shape, angle, distance, \
colour, label or print are not a fail, and the product may be held, turned, upside down or \
partly hidden. Fail the product only if it shows a part a real one can't have there, two \
sides at once, or a label that didn't turn with it."""


def test_the_start_picture_judge_is_unchanged_from_the_one_tested() -> None:
    assert STARTING_PICTURE_CHECK == THE_JUDGE_AS_TESTED
    assert PICTURES_SHOWN == "The picture to judge is first; the shop photo, when shown, is second."


def test_the_start_picture_judge_runs_as_tested() -> None:
    assert MODEL_FOR_PURPOSE["check_starting_picture"] == "gpt-6.2-sol"
    assert (ASKS, FAILS_TO_FAIL) == (3, 2)


# #350 retires the three motion questions with Julian's approval. PRODUCT's question,
# model and frame rates remain pinned below.


def test_the_picture_check_keeps_its_two_approved_questions_word_for_word() -> None:
    """Both picture checks keep the questions on product fidelity and physics."""
    from agents.scene_agent.picture_check import instructions

    end = " ".join(instructions(starting=False).split())
    starting = " ".join(instructions(starting=True).split())
    question_1 = (
        "1. Does the product, with what is inside it, look the same as in its photos: its shape, "
        "colours, parts, printed words and contents? Where the photos don't show a part, the "
        "page's words say how it looks. Very tiny letters, such as the fine print on a label, "
        "don't fail it. Big letters, such as the brand name and the main logo words, must still "
        "match. If neither the photos nor the page shows what a part looks like, a plausible "
        "version passes. A shiny surface mirrors what is around it, so the colours of the scene "
        "seen in a shiny product (a warm skin tone, a dress, the room's light) are reflections, "
        "natural, and never fail it; judge its colour from the parts that reflect nothing."
    )
    assert question_1 in end
    assert question_1 in starting
    question_2 = (
        "2. Does anything in the picture break physics: something no real camera could film, "
        "such as a person brushing hair with no head under it, a hand that isn't joined to an arm, "
        "an object floating, or a thing passing through another? A slightly wrong hand "
        "doesn't fail it."
    )
    assert question_2 in end
    assert question_2 in starting


# Spec #1688 part 12.2 (Julian, Dec 14 2026): question 2 names a worn or held product pasted
# flat over the body, right after the slightly-wrong-hand sentence and before the closing one.
LAID_FLAT_AS_APPROVED = (
    "A product that is worn or held must sit on the body as a real object would: a ring goes "
    "around the finger and follows its curve, a strap wraps the wrist, a held thing is gripped. "
    "Fail question 2 when the product looks like a flat picture laid over the body or the "
    "scene: a straight strip lying across a finger instead of around it, or a faint box or "
    "patch of different skin or surface around the product."
)


@pytest.mark.parametrize("starting", [True, False])
def test_question_2_fails_a_worn_or_held_product_laid_flat_over_the_body(starting: bool) -> None:
    from agents.scene_agent.picture_check import instructions

    checked = " ".join(instructions(starting=starting).split())
    hand = "A slightly wrong hand doesn't fail it."
    closing = "Fail a question only for what you can see in the picture"
    assert f"{hand} {LAID_FLAT_AS_APPROVED} " in checked
    assert checked.index(hand) < checked.index(LAID_FLAT_AS_APPROVED) < checked.index(closing)


# #1626 (spec #1623): Julian's wording of Dec 11 2026 for a tiny product checked enlarged,
# after a pickier first wording failed pictures for differences that only show enlarged, and
# for the warm light of a guide photo. Added only when the enlarged cut is sent.
ENLARGED_CHECK_AS_APPROVED = (
    "The last pictures are an enlarged cut of the product in the picture to check, then "
    "enlarged real photos of the product at about the same scale. They are enlarged many times "
    "beyond how the ad shows the product. Judge question 1's shape on them like this. Look over "
    "the whole surface of the product in the cut first. Fail it for a part the real product "
    "does not have, such as an added ring, loop, stub or stone, or a hole or dark dot on its "
    "surface, even a small one; for a missing part; or for clearly different proportions: a "
    "part about a fifth or more thinner, slimmer, shorter or wider than in the real photos, "
    "such as a thin, wire-like piece where the real one is a solid block. Do not fail it for a "
    "smaller difference in proportions that only shows at this enlargement: a part a little "
    "slimmer, straighter, squarer or less tapered, or links a little bigger or smaller. A real "
    "photo's light can shift its colour, so a slight tint does not fail it; a clearly "
    "different colour or material than the other product photos show does."
)


def test_the_enlarged_check_paragraph_is_unchanged_from_the_one_approved() -> None:
    from agents.scene_agent.picture_check import (
        CHECK_BELOW,
        ENLARGED_CHECK_PARAGRAPH,
        instructions,
    )

    assert ENLARGED_CHECK_PARAGRAPH == ENLARGED_CHECK_AS_APPROVED
    assert CHECK_BELOW == 150
    for starting in (True, False):
        assert ENLARGED_CHECK_PARAGRAPH not in instructions(starting)


# Spec #1688 part 19 (Julian, Dec 14 2026): question 3 no longer fails a starting picture whose
# action has already begun; a product still closed when the action needs it open fails.
ACTION_BEGUN_AS_APPROVED = (
    "An action that has already begun in this first frame is not by itself a reason to fail "
    "it: a hand already lifting, pouring or putting on the product, or a thing already lifted "
    "off it, passes. A product still closed while the action needs it open fails as before."
)
STARTING_PICTURE_CONTEXT_AS_APPROVED = """\
This is the starting picture: the first frame of the scene, which is filmed from it. You are \
given the scene's kind, its line and its action.
3. Is the product visibly ready for the scene's action in this first frame? A product \
closed when the action needs it to start open fails. If the action can start with the \
product closed, or the scene only shows the problem, it passes. An action that has already \
begun in this first frame is not by itself a reason to fail it: a hand already lifting, \
pouring or putting on the product, or a thing already lifted off it, passes. A product still \
closed while the action needs it open fails as before.
"""


def test_question_3_is_word_for_word_as_approved() -> None:
    from agents.scene_agent.picture_check import STARTING_PICTURE_CONTEXT, StartingPictureAnswers

    assert STARTING_PICTURE_CONTEXT == STARTING_PICTURE_CONTEXT_AS_APPROVED
    assert StartingPictureAnswers.model_fields["product_ready"].description == (
        "Question 3: is the product visibly ready for the scene's action? "
        "An action that has already begun passes."
    )


def test_only_the_starting_picture_is_told_an_action_already_begun_passes() -> None:
    from agents.scene_agent.picture_check import instructions

    def told(starting: bool, passed_start: bool = False) -> str:
        return " ".join(instructions(starting, passed_start=passed_start).split())

    assert ACTION_BEGUN_AS_APPROVED in told(starting=True)
    assert ACTION_BEGUN_AS_APPROVED not in told(starting=False)
    assert ACTION_BEGUN_AS_APPROVED not in told(starting=False, passed_start=True)
