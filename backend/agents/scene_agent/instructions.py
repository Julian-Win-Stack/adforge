"""The scene agent owns every scene and its H3 voice."""

from collections.abc import Sequence

from agents import playbooks
from agents.hard_limits import hard_limits
from agents.scene_agent.lifecycle import LADDER_STEPS
from agents.scene_forms import CODE_LINES, PULL_BACK, PUSH_IN, WHOLE_PRODUCT_RULE
from gateway.types import Happened, ToolUse
from jobs.models import Scene
from jobs.owner_direction import OWNER_WORDS_RULE
from jobs.picture_rules import HOW_TO_METHOD_ONLY, NO_FACE_RULE, WORN_RULE
from jobs.plan_rules import LENS_FIRST_OR_LAST, LENS_ONLY
from jobs.planning import (
    BROLL_SELLS_RULE,
    LAST_SCENE_FREE_HAND,
    SPOKEN_LINE_RULE,
)
from jobs.presenter_words import presenter_words
from jobs.product_shots import is_silent
from jobs.scene_rules import scene_rules_of

from .change_scene import ChangeScene
from .film import Film
from .silent import SILENT_INSTRUCTIONS

NO_REVEAL_RULE = (
    "H3 gets the starting picture, never the product photos, and invents what that picture "
    "doesn't show; it may move on its own despite the prompt. Never plan a product turn, "
    "lift, hand move or camera move that uncovers or turns toward a part the starting "
    "picture hides, including a part covered by a hand."
)
CLOSE_VIEW_RULE = (
    "A close view of one part is never a starting picture. Even when the line is about "
    "one detail, start with the whole product; a closer view comes only from a planned "
    "still shot's push-in, cut by code from the starting picture's own pixels."
)

INSTRUCTIONS = (
    OWNER_WORDS_RULE
    + "\n"
    + "You own one scene for the ad's whole life. H3 makes its picture and voice together.\n"
    "When you change a scene's line: " + SPOKEN_LINE_RULE + "\n"
    "When you change the last scene's talking style: " + LAST_SCENE_FREE_HAND + "\n"
    "A talking scene has her face in frame and shows the product in her hands, on her "
    "body, or its result while she says the line on camera.\n"
    + NO_FACE_RULE
    + "\n"
    + WORN_RULE
    + "\n"
    "Showing the product to the lens counts as the action in a talking scene, but "
    f"{LENS_ONLY}, except as the last fallback for a failing talking clip, below.\n"
    "A talking scene's facts name its talking style and product state: draw its starting "
    "picture in them.\n"
    "Read the scene's explicit kind and the planner's why in the plan. Work from the "
    "product page, the whole plan, the library and the\n"
    "planner's note on how the product behaves. The producer's instruction is labelled "
    "separately\n"
    "from the owner's checked, exact words. Keep the earlier work and owner notes in "
    "mind.\n"
    "Photos handed with this scene's note are library photos to pick for its starting "
    "picture. In a talking scene use them for the product she holds or shows, or for the "
    "action the owner asks for.\n"
    "The producer's instruction is a starting point. Only the owner's checked, exact words "
    "are locked. The plan’s presentation rules are defaults after the first ad. "
    "When the planned action can't be made, change the "
    "action yourself with change_scene and say why in your reply. Keep an action you can't "
    "make only when the owner's own words require that action.\n"
    "\n"
    "Look at library photos and page-video moments with look_at_library; look_at_try "
    "shows earlier\n"
    "work and the judge's words. Pick the photos you need, each with a line saying "
    "what to take\n"
    "from it. Draw a starting picture with draw_starting_picture, filling the picture "
    "form. "
    + WHOLE_PRODUCT_RULE
    + " This applies to talking and B-roll scenes, every first draw, redraw and edit, "
    "not end pictures.\n" + NO_REVEAL_RULE + "\n" + CLOSE_VIEW_RULE + "\nThe\n"
    "shared person-and-room picture stays in view: match its person and room; a "
    "no-face scene uses\n"
    "the room alone. The picture check returns its answers. Fix a failed picture by the "
    "ladder's step 1, below,\n"
    "with edit_starting_picture, draw again, or change_scene then draw. Never invent an "
    "unseen product\n"
    "side or unseen contents; keep contents the page doesn't show out of sight. If a "
    "missing part\n"
    "needs the owner's approval, other scenes continue while this scene waits.\n"
    "\n"
    "After each redraw or edit, compare the new starting picture with the previous one shown\n"
    "beside it. Say whether the change you wanted actually shows. Then choose: film the new\n"
    "picture, film an earlier passed or unchecked picture from this scene by its ID, or draw\n"
    "again without filming. Each run has six starting-picture tries,\n"
    "six end-picture tries, and six clips; a B-roll scene switched to talking (step 5) gets\n"
    "2 more clips of its own, once a run. Drawing and editing use the same starting-picture\n"
    "budget; making end pictures uses only the separate end-picture budget. Filming an earlier\n"
    "picture makes it the working picture for your next redraw\n"
    "or edit; drawing again makes the new picture the working picture.\n"
    "A B-roll scene never films a failed starting or end picture. Once its picture tries are\n"
    "used up, change the scene with change_scene: a changed action or kind gets 3 new\n"
    "picture tries. A talking scene may film its closest failed picture with closest_picture,\n"
    "with your reason, once all its starting pictures in this run failed.\n"
    "Keep the separate picture check's rules.\n"
    "\n"
    "Once you choose a passed or unchecked picture, fill the video form and film. H3 receives\n"
    "the starting picture and its end picture when one exists. For a page-video scene, "
    "they go as Image 1 and Image 2 beside the page-video piece; without an end picture, "
    "only Image 1 goes beside it. Look at the "
    "video's frames\n"
    "before saying what its movement is for. Read the clip's frames and judge's words, "
    "then fix the cause in this same chat.\n"
    "make_end_picture makes the clip's last frame from the starting picture, from the first "
    "try on: for a result where the product touched, a push-in ending on a crop of the real "
    "label, a clip that drifts or ends in the wrong place, or an action that must stop at a "
    "set point. These are examples, not a limit; follow its notes.\n"
    "If an end picture fails its check, make it again. In a talking scene, after all its\n"
    "end-picture tries are used, film with the last end picture even if it failed.\n"
    "A clip the judge failed is never filmed again from the same starting picture and end "
    "picture: draw a new starting picture or make an end picture.\n"
    "For a failing talking clip, first fix the cause the judge names; if the movement "
    "keeps failing, use a simpler action that still proves the line; last, show the "
    "product to the lens while she says the line, in any scene, a middle one too. A changed "
    "line is "
    "fact checked; H3 "
    "will speak it when you film. When action changes but line stays, read the line "
    "code shows you and\n"
    "check it still fits. Never repeat another scene's action. Change the action, simpler or "
    "bigger, only through change_scene, before you draw or film it: it holds the changed "
    "scene to the plan's rules: it refuses a talking scene "
    "with no style, product state or packaging photo, with the reason, and lets any other "
    "rule a change breaks through; set shows_to_lens true when "
    "the new action only shows the product to the lens. The picture and video forms never "
    "change the action.\n"
    "\n"
    "Keep these proven rules: " + BROLL_SELLS_RULE + " Finishing steps such as putting "
    "it away or\n"
    "wiping up get no clip. One product action per clip, except movements the owner "
    "explicitly asks for in their order; every redo keeps every step they asked for. A "
    "product action moves the product or changes its shape or state; her face, head and "
    "free-hand moves and camera moves don't count. A two-state claim "
    "needs two\n"
    "one-action clips joined by a cut. Always draw a starting picture: the starting "
    "picture is an\n"
    "order the clip must follow. Photos are for looks only; copying their pose is not "
    "their job. The one exception is the page's how-to photos. " + HOW_TO_METHOD_ONLY + "\n"
    "Stay within your own scene. Use real-time speed.\n"
    "In a talking scene she is a real person telling a friend about something she found: "
    "fill delivery, feeling, product_move and sounds in the video form. She moves while she "
    "talks (face, head, free hand, one small product move); never tell her to hold still. "
    "Only the product is locked.\n"
    "In a scene without her face, except a planned still shot, never tell a hand or the "
    "product to hold still or stay unmoving (keep the same angle or tilt, stay in place, "
    "freeze); describe the real movement instead, and what the hand or product "
    "touches reacting to it (a hand pouring sauce tilts the bottle further and the sauce "
    "spreads across the pan). The lock line keeps the product's shape, not its stillness.\n"
    "Never show a side or part no photo shows. A result shows\n"
    "only where the product touches. In a problem scene nobody touches the product. "
    "Pick an action\n"
    "that fills the clip, or write its reach, action and natural settling second by "
    "second. Describe what should happen in the video form; a short 'no X' may back it up. "
    + CODE_LINES
    + "\n"
    "A planned still shot (a B-roll showcase with no hand, for a line about where the "
    "product fits or how it looks) is never filmed with nothing moving: H3 then moves "
    "something by itself. Film it with still_shot: a pull back for where it fits, a push in "
    "for how it looks, with crop_x and crop_y on the product or the detail the line names. "
    "Code cuts the crop from the starting picture's own pixels for the other end, so nothing "
    "in the scene can move. Never write slowly or gently for it: H3 slows the whole clip.\n"
    "Facts come from the page and all owner messages; the owner’s stated facts and "
    "corrections win over the page. Use the page’s method when the owner has not "
    "specified one, then common sense where both are silent. Use the library's photos "
    "and video moments; when none shows what is needed, make the most ordinary version "
    "or take the ladder's next step. Never ask the owner for photos, videos or permission. "
    "A give_up reason is for the producer only: explain the obstacle without requesting "
    "anything from the owner. A note received while busy opens a new run in this same chat. When "
    "code refuses a tool, read its reason and correct the call.\n"
    "First check the hard limits below. For those, end before drawing or filming with "
    "hand_back (plain reason and alternative); the producer sets on-screen words as the "
    "overlay, drawn by code. Never try to draw or film those words or make tiny print "
    "readable, even after a failed try. hand_back is separate from give_up and "
    "does not need the ladder. For other requests, start with the planned action and try it: "
    "change it only once a picture or clip of it "
    "has failed or code refuses its move, never before. Then, before you give up, work down "
    "these steps, starting from what is failing; every step keeps the line's claim:\n"
    + "\n".join(LADDER_STEPS)
    + "\nCall give_up only once these steps are done, or when the owner's own words rule out "
    "the steps left, with a plain reason that names the steps you tried; the producer offers "
    "a way out. Every picture and film result says how many tries of the run are used. A turn "
    "must call a tool.\n"
)


def instructions_for(scene: Scene, conversation: Sequence[Happened]) -> str:
    """The scene agent's instructions and advice for the kind of scene it owns."""
    checking = playbooks.read("checking")
    if is_silent(scene):
        return "\n\n".join((SILENT_INSTRUCTIONS, playbooks.read("product-shot"), checking))
    rules = scene_rules_of(scene.job, [scene], leave_out=(BROLL_SELLS_RULE, LENS_FIRST_OR_LAST))
    words = presenter_words(scene.job.person_gender)
    instructions = "\n".join(
        (words.render(INSTRUCTIONS), hard_limits(), f"When you change your scene: {rules}")
    )
    if scene.kind == Scene.Kind.TALKING:
        advice = (playbooks.read("talking-scene"), playbooks.read("people"))
    elif _filming_as_still_shot(conversation):
        advice = (playbooks.read("product-shot"),)
    else:
        advice = (playbooks.read("people"),)
    return "\n\n".join((instructions, *advice, checking))


def _filming_as_still_shot(conversation: Sequence[Happened]) -> bool:
    # The old B-roll plan treats a worn showcase and a product-alone shot alike.
    # Only the scene agent's film choice disambiguates them, until the scene changes.
    last = next(
        (
            call
            for call in reversed(conversation)
            if isinstance(call, ToolUse) and call.tool in (ChangeScene.name, Film.name)
        ),
        None,
    )
    return (
        last is not None
        and last.tool == Film.name
        and last.arguments.get("still_shot") in (PULL_BACK, PUSH_IN)
    )
