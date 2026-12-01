"""The scene agent's retained machine rules, pinned by the rebuild inventory."""

import pytest

from agents.scene_agent.instructions import INSTRUCTIONS
from agents.scene_forms import CODE_LINES

# #810 keeps the six-picture budgets in a3-037 and a3-038.
KEPT_RULES = {
    "a3-001": "You own one scene for the ad's whole life. H3 makes its picture and voice together.",
    "a3-002": "After the first ad, the owner's clear request wins over those defaults.",
    "a3-017": (
        "The producer's instruction is a starting point. Only the owner's checked, exact words "
        "are locked. The plan's presentation rules are defaults after the first ad."
    ),
    "a3-018": (
        "When the planned action can't be made, change the action yourself with change_scene and "
        "say why in your reply. Keep an action you can't make only when the owner's own words "
        "require that action."
    ),
    "a3-019": (
        "Photos handed with this scene's note are library photos to pick for its starting picture. "
        "In a talking scene use them for the product she holds or shows, or for the action the "
        "owner asks for."
    ),
    "a3-020": "Pick the library photos you need, each with a line saying what to take from it.",
    "a3-034": (
        "If a missing part needs the owner's approval, other scenes continue "
        "while this scene waits."
    ),
    "a3-035": (
        "After each redraw or edit, compare the new starting picture with the previous one shown "
        "beside it. Say whether the change you wanted actually shows."
    ),
    "a3-036": (
        "Then choose: film the new picture, film an earlier passed or unchecked picture from this "
        "scene by its ID, or draw again without filming."
    ),
    "a3-037": "A run starts with six starting-picture tries, shared by drawing and editing.",
    "a3-038": "It has a separate budget of six end-picture tries.",
    "a3-044": (
        "Filming an earlier picture makes it the working picture for your next redraw or edit. "
        "Drawing again makes the new picture the working picture."
    ),
    "a3-052": (
        "In picture mode H3 receives only the starting picture and its end picture when one exists."
    ),
    "a3-053": (
        "For a page-video scene, they go as Image 1 and Image 2 beside the page-video piece. "
        "Without an end picture, only Image 1 goes beside it. "
        "The prompt adds 'The clip starts exactly like Image 1.'"
    ),
    "a3-066": (
        "A changed line or action is fact checked before the change is saved. "
        "A failed fact check refuses the change."
    ),
    "a3-069": (
        "Change the action only through change_scene, before drawing or filming it. "
        "The picture and video forms never change the action."
    ),
    "a3-101": (
        "Always draw a starting picture with draw_starting_picture, filling the picture form. "
        "The clip must follow the starting picture and its end picture when one exists."
    ),
    "a3-106": "Stay within your own scene.",
    "a3-111": "Never show a side or part no photo shows.",
    "a3-118": CODE_LINES,
    "a3-127": (
        "Facts come from the page and all owner messages. The owner's stated facts and "
        "corrections win over the page. Use the page's method when the owner has not "
        "specified one, then common sense where both are silent."
    ),
    "a3-130": (
        "A note received while busy opens a new run in this same chat. "
        "Pending tool calls from the old run are refused until you read the note. "
        "Read it before choosing your next tool."
    ),
    "a3-131": "When code refuses a tool, read its reason and correct the call.",
    "a3-151": (
        "Call give_up with a plain reason that names what you tried when no workable approach "
        "remains or when the owner's own words rule out the remaining approaches."
    ),
    "a3-157": "A turn must call a tool.",
}


@pytest.mark.parametrize("rule", KEPT_RULES)
def test_the_scene_agent_keeps_its_machine_rules(rule: str) -> None:
    assert KEPT_RULES[rule] in " ".join(INSTRUCTIONS.split())
