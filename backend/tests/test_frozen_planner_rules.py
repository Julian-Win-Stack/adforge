"""Approved planner rules, pinned to their wording and behavior."""

import pytest

from jobs.planning import (
    BROLL_ONE_ACTION_INSTRUCTIONS,
    PLAN_INSTRUCTIONS,
)


def test_h3_kind_choice_and_line_length_rules_stay_as_approved() -> None:
    # "At least one B-roll" starts at three scenes; a shorter ad may end on either kind.
    assert (
        "The first scene is always the person talking to camera. The scenes between the first "
        "and the last are B-roll by default: one of them may be talking only in the style "
        # #653: Julian removed filming the applying, even when a page photo/video shows it.
        '"talking while doing it", with her using the product on herself (for contents used '
        "on the body, such as a cream, foam, gel, serum, lotion, cleanser or makeup, she never "
        "applies them: she shows the finished spot or the contents coming out onto her "
        "fingertip or palm instead). Every ad of three or "
        "more scenes has at least one B-roll scene, centred on the product. When a real demo "
        "is hard, "
        "film before and after using it, the feature up close or the feeling after, such as "
        "a greasy stovetop before a degreaser and spotless after it. For each scene ask: can "
        "she show what this line says with the product in her hands or on herself, at arm's "
        "length? If yes, "
        'choose kind "talking": her face is in frame and she talks while showing the product, '
        "using it, or showing its result. Showing the product to the lens counts as its action; "
        "never a plain talking head. Only the first or the last scene may just show the product "
        "to the lens: set shows_to_lens true for a scene whose action only shows the product to "
        'the lens. If no, choose kind "broll". A B-roll scene never shows her face: it may show '
        "any part of her body with the product, such as her hands, feet, legs, wrist or neck, "
        "and her voice speaks off camera. The one exception: a B-roll scene where a one-sided "
        'brush works on her hair shows her face ("has face"), her voice still off camera. '
        # The exception: Julian's hair rule, Nov 10 2026 02:00 (jobs/picture_rules.py).
        "Give kind_why: what her hands cannot show. "
        "For either kind, shows names its one action with the product, never null. The action and "
        "every claim must come from the page, the product photos or the shop owner's words. "
        "The first scene stays talking even when it can only show the product to the lens. "
    ) in PLAN_INSTRUCTIONS
    assert (
        "A B-roll scene has no talking style or product state. "
        "With no target length, plan 3 or 4 scenes: the hook, 1 or 2 body scenes and the call to "
        "action, aiming for about 30 seconds, never over 35 seconds in whole clips and the end "
        # 2.8 words a second: spec #401 (#407), same speech time per line as before.
        "card. Write lines of about 13 to 18 words at 2.8 words a second. With a target, use as "
        "many scenes as it needs and fit the owner's length, which counts the end card too. "
        "Every line must take at least 4 and at most 14 seconds (12 to 39 words) at that speed. "
        "H3 makes the voice from the same voice description in every clip; no voice file is made "
        "in advance. Each action fills the clip and ends with an action after the last word. "
        "The one-action rule below applies to both kinds. A B-roll scene's action is in no other "
        "scene; talking scenes may share one, such as the first and the last scene both showing "
        "the product to the lens.\n"
    ) in PLAN_INSTRUCTIONS
    assert BROLL_ONE_ACTION_INSTRUCTIONS in PLAN_INSTRUCTIONS
    assert "Every scene between them is a B-roll scene" not in PLAN_INSTRUCTIONS
    # "has face" only for a one-sided brush on her hair (Julian, Nov 10 2026 02:00): the
    # exception said twice with the no-face rule, and once in who is in a B-roll scene.
    assert PLAN_INSTRUCTIONS.count('"has face"') == 3
    assert PLAN_INSTRUCTIONS.count("one-sided brush") == 4


FROZEN = [
    pytest.param(
        "Putting the product on or taking it off, attaching, fitting or adjusting it is a "
        "movement of its own: a scene films it or what comes after it, never both.",
        id="A2 two end states are two clips (#5 bag PERFECT)",
    ),
    pytest.param(
        "When a claim needs two end states, give each its own B-roll scene, back to back, "
        "each with its own line and its one action, and mark the second as the second state.",
        id="A2 two end states are two scenes, the second marked (#5 bag PERFECT)",
    ),
    pytest.param(
        "When the page or the line lists steps for using the product, film only the main step, "
        "the one that shows it working, such as the cloth wiping a stain away rather than "
        # Julian, Nov 15 2026 (regression-3): the line no longer narrates that step.
        "spraying, waiting and rinsing.",
        id="A3 main step only (#8 toilet PERFECT)",
    ),
    pytest.param(
        "A hand never turns, flips or spins the product, and it never spins by itself, to show "
        "it or another side of it:",
        id="A11 never turn or flip, planner (#12 V3 and round 1 #12 FAIL)",
    ),
    pytest.param(
        "The first scene is always the person talking to camera.",
        id="A16 first scene talking (round 1, all 5 ads)",
    ),
    pytest.param(
        "Give each B-roll scene a different action: never film the same action in two scenes.",
        id="#210-10 a different action per B-roll scene",
    ),
    pytest.param(
        "The video moments show how the product is really used: plan from them.",
        id="#210-10 plan from the moments",
    ),
    pytest.param(
        "Plan only actions the product really does: ones the page, the shop owner's words or a "
        "video moment shows it doing, or the ordinary physical use allowed below.",
        id="#210-10 only actions the product really does (requirement 9)",
    ),
]


@pytest.mark.parametrize("sentence", FROZEN)
def test_a_proven_rule_is_still_in_its_prompt_word_for_word(sentence: str) -> None:
    assert sentence in PLAN_INSTRUCTIONS


PLANNER_VIDEO_PICTURE = (
    "A picture marked as from the product's video is a product photo like every other, "
    "showing the product's looks at that moment; the line beside it says what it shows that "
    "no photo shows."
)
PLANNER_VIDEO_WORDS = (
    "What the product's video says is the shop's own words, used like the page text; "
    '"music only" means it says nothing.'
)


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(PLANNER_VIDEO_PICTURE, id="planner: a video picture is a product photo"),
        pytest.param(PLANNER_VIDEO_WORDS, id="planner: what the video says is the shop's"),
    ],
)
def test_the_product_videos_lines_are_as_approved(line: str) -> None:
    assert " ".join(line.split()) in " ".join(PLAN_INSTRUCTIONS.split())
