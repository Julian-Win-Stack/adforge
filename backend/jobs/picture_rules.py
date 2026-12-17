"""Product reference requirements shared by the picture and video forms."""

# Round 11 clip 4250: a sealed stick pack was "poured" without being opened.
OPEN_RULE = (
    "The product is shown ready for its action (a pack torn, a cap off) only when a page "
    "photo shows what it looks like open (the dropper, the pump, the powder)."
)

# Proven rule, widened from "a side" with Julian's OK, Nov 6 06:13.
# Julian approved rewording as a model fact on Dec 5, 2026 (#1255).
SIDE_RULE = (
    "The model invents any side or part of the product that no photo shows (a back, an "
    "inside, a clasp, an open state), so keep a photographed side to the camera. The product "
    "as photographed can be shown in a new situation, such as in a hand or on a table."
)
PACKAGING_FACT = (
    "The picture model makes up names, logos and printing on packaging, so draw packaging "
    "without shop names, logos or printing unless it is drawn from a library photo of the "
    "shop's own packaging."
)
# Ticket #477: what a page's how-to photo (a guide, steps, a recipe card) is followed for, by
# the planner and the scene agent alike.
HOW_TO_METHOD_ONLY = (
    "Follow their method: what goes in, the steps and their order. Never copy their pose, "
    "hands or framing, and never their printed words."
)

# Spec #1776 Part 4: the picture-fix facts, after an owner's fix from a right-panel box, at
# the end of a file_scene_change answer, and in the same-picture question. The first sentence
# stays true when the owner's ask is about music, words on screen or speech.
PICTURE_FIX_FACTS = (
    "A fault in how the product or a shot looks is mostly in the starting picture. The same "
    "picture mostly gives the same result, and new words alone mostly don't fix it. Three ways "
    "to change the pictures: a new starting picture (from another photo or with another "
    "description), new start and end pictures, or change the shot itself in the plan with "
    "edit_scene. You choose which."
)
