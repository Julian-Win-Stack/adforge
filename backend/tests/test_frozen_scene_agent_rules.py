"""Approved scene agent instructions, pinned to their wording and behavior."""

import pytest

# Spec #303 keeps the proven rules in the live scene agent, after retiring the old writer.
SCENE_PROVEN_RULES = [
    # Julian's round 2 rule (Oct 9), back in place of the proof rule with his OK (#437,
    # Nov 7 2026).
    "Every B-roll scene does something with the product that sells it: a hand only holding, "
    "placing, setting down, standing up or pointing at the product isn't B-roll, except a "
    "still shot of it when the line is about exactly where it fits or how it looks, or the "
    # #653: Julian's Nov 14 OK removes the page-photo/video applying exception.
    "product held next to its result on her body, for contents used on the body.",
    "Finishing steps such as putting it away or wiping up get no clip.",
    # Narrowed to product actions with Julian's OK (Nov 8 2026, thread "Design ad hook and
    # emotional after"): the fails behind it were product steps (Oct 6 bag, Oct 8 curler).
    "One product action per clip, except movements the owner explicitly asks for in their "
    "order; every redo keeps every step they asked for. A product action moves the product "
    "or changes its shape or state; her face, head and free-hand moves and camera moves "
    "don't count.",
    "A two-state claim needs two one-action clips joined by a cut.",
    "Always draw a starting picture: the starting picture is an order the clip must follow.",
    "Photos are for looks only; copying their pose is not their job.",
    "Use real-time speed.",
    "Never show a side or part no photo shows.",
    "A result shows only where the product touches.",
    "In a problem scene nobody touches the product.",
]


@pytest.mark.parametrize("sentence", SCENE_PROVEN_RULES)
def test_the_live_scene_agent_keeps_the_other_proven_rules_word_for_word(sentence: str) -> None:
    from agents.scene_agent.instructions import INSTRUCTIONS

    assert sentence in " ".join(INSTRUCTIONS.split())


H3_SCENE_RULES = [
    # #373: starting/end pictures use reference roles beside a page-video piece.
    "H3 receives the starting picture and its end picture when one exists. For a "
    "page-video scene, they go as Image 1 and Image 2 beside the page-video piece; "
    "without an end picture, only Image 1 goes beside it.",
    "A talking scene has her face in frame and shows the product in her hands, on her body, "
    "or its result while she says the line on camera.",
    # Widened from "hands and product only" with Julian's OK (Nov 8 19:03, round 12 Crocs).
    "A B-roll scene never shows her face: it may show any part of her body with the product, "
    "such as her hands, feet, legs, wrist or neck, and her voice speaks off camera. The one "
    "exception: a B-roll scene where a one-sided brush works on her hair shows her face "
    '("has face"), her voice still off camera.',
    # Julian, Nov 8 (round 12 Crocs): a worn product copies the page photo's outfit.
    "When the product is worn, draw it as a page photo shows it worn (pick that photo) and "
    "copy everything from that photo except the face, the room and the pose: the outfit, "
    "the styling and how it is worn. Never make up an outfit. The room stays the shared "
    "room, and the pose follows the scene's action.",
    # Narrowed with Julian's OK (Nov 6 05:59, spec #401): only the first or the last scene may
    # just show the product to the lens. Its last fallback works in any scene (his OK, Nov 9
    # 00:34, rules review rule 1).
    "Showing the product to the lens counts as the action in a talking scene, but only the "
    "first or the last scene may just show the product to the lens, except as the last "
    "fallback for a failing talking clip, below.",
    "For a failing talking clip, first fix the cause the judge names; if the movement keeps "
    "failing, use a simpler action that still proves the line; last, show the product to "
    "the lens while she says the line, in any scene, a middle one too.",
]


@pytest.mark.parametrize("sentence", [*H3_SCENE_RULES, SCENE_PROVEN_RULES[0]])
def test_h3_scene_agents_keep_the_approved_kind_and_fallback_rules(sentence: str) -> None:
    from agents.scene_agent.instructions import INSTRUCTIONS

    assert sentence in " ".join(INSTRUCTIONS.split())
