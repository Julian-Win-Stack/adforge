"""The scene agent's machine rules and its scene's playbooks."""

from agents import playbooks
from agents.scene_forms import BROLL_CODE_LINES, CODE_LINES, NO_CLIP_SPEECH
from jobs.models import Scene
from jobs.owner_direction import OWNER_WORDS_RULE
from jobs.presenter_words import presenter_words
from jobs.scene_paths import can_redraw_shop_model

SECOND_CLIP = (
    "Change what caused the problem on a retry. After two failed starting pictures of the same "
    "kind or two failed clips of the same action, switch approaches. Try a simpler action, "
    "make the product larger, change the framing, fix the end picture after drift, or use "
    "the shop's photo. Never make a third try the same way."
)
KEEP_CLIP = (
    "The clip judge reports what it sees. Decide from the frames. When the product looks right "
    "throughout, keep a clip if at least two clean seconds visibly move and show what the shot "
    "is for, even if that part is shorter than planned. Film again only when the fault is in "
    "the main beat, the product looks wrong anywhere, or fewer than two clean seconds remain. "
    "With keep_clip, mark the "
    "clean seconds and say what is wrong outside them, or say it is clean all the way. "
    "The Producer will cut it and make up any time. If no usable clip or other approach "
    "remains, use give_up and suggest another way to make the same shot."
)
OWNER_REMAKE = (
    "Compare the new clip with the owner's words and the change they asked for before deciding "
    "whether it is fixed. You may keep the earlier clip as try 0.\n"
    "If it isn't fixed and you film another clip, take a different approach."
)
STEP_LINE = (
    "In step_line, you can give the shop owner one short sentence saying what you saw and what "
    "you are doing next."
)
END_PICTURE_GUIDANCE = (
    "Film from one starting picture by default. Use an end picture only for a zoom on the "
    "product alone that must land on a real detail cropped from the real photo, an exact last "
    "frame required by the shot, or a retry after the product changed shape or drifted near "
    "the end."
)


def _opening(filming: str) -> str:
    return (
        OWNER_WORDS_RULE + f"\nYou own one scene for the ad's whole life. {filming}\n"
        "Stay within your own scene.\n"
        "The producer's instruction is labelled separately from the owner's checked, exact words. "
        "The producer's instruction is a starting point. Only the owner's checked, exact words "
        "are locked. "
        "When the planned action can't be made, change the action yourself with change_scene and "
        "say why in your reply. Keep an action you can't make only when the owner's own words "
        "require that action.\n"
        "Photos handed with this scene's note are library photos to pick for its starting picture. "
    )


_TALKING_PHOTOS = (
    "In a talking scene use them for the product she holds or shows, or for the action the "
    "owner asks for.\n"
)
_FORM_INSTRUCTIONS = (
    "\n"
    "Look at library photos and page-video moments with look_at_library. "
    "Use look_at_try to see earlier work and the judge's words. "
    "Pick the library photos you need, each with a line saying what to take from it. "
    "Always draw a starting picture with draw_starting_picture, filling the picture form. "
    "The clip must follow the starting picture and its end picture when one exists. "
    "Never show a side or part no photo shows.\n"
    + END_PICTURE_GUIDANCE
    + "\nIf a missing part needs the owner's approval, other scenes continue while this "
    "scene waits.\n"
    "After each redraw or edit, compare the new starting picture with the previous one shown "
    "beside it. Say whether the change you wanted actually shows. Then choose: film the new "
    "picture, film an earlier current picture from this scene by its ID, or draw "
    "again without filming. Filming an earlier picture makes it the working picture for your "
    "next redraw or edit. Drawing again makes the new picture the working picture.\n"
    "Use the picture check's findings to decide whether to film or try another picture.\n"
    "A run starts with six starting-picture tries, shared by drawing and editing. "
    "It has a separate budget of six end-picture tries. Each run can film up to two clips. "
    "Every picture and film result says how many tries of the run are used.\n"
    + SECOND_CLIP
    + "\n"
    + KEEP_CLIP
    + "\n"
    "\n"
    "In picture mode H3 receives only the starting picture and its end picture when one exists. "
    "For a page-video scene, they go as Image 1 and Image 2 beside the page-video piece. "
    "Without an end picture, only Image 1 goes beside it. The prompt adds "
    "'The clip starts exactly like Image 1.'\n"
    "Change the action only through change_scene, before drawing or filming it. "
    "The picture and video forms never change the action. "
    "Read any cohesion finding the change reports about how the scene fits the rest of the ad. "
    "A changed line or action is fact checked before the change is saved. A failed fact "
    "check refuses the change. "
)
_SPOKEN_LINE = "H3 will speak the checked line when you film.\n"
_CLOSING_INSTRUCTIONS = (
    "\nFacts come from the page and all owner messages. The owner's stated facts and "
    "corrections win over the page. Use the page's method when the owner has not "
    "specified one, then common sense where both are silent.\n"
    "A note received while busy opens a new run in this same chat. "
    "Pending tool calls from the old run are refused until you read the note. "
    "Read it before choosing your next tool. "
    "When code refuses a tool, read its reason and correct the call. "
    "Call give_up with a plain reason that names what you tried when no workable approach "
    "remains or when the owner's own words rule out the remaining approaches. "
    "Suggest a drawn shot from the same photo, another photo, or a different action that "
    "serves the same idea. A turn must call a tool.\n"
)

INSTRUCTIONS = (
    _opening("H3 makes its picture and voice together.")
    + _TALKING_PHOTOS
    + _FORM_INSTRUCTIONS
    + _SPOKEN_LINE
    + CODE_LINES
    + _CLOSING_INSTRUCTIONS
)
MUSIC_ONLY_INSTRUCTIONS = (
    _opening("H3 films the picture. The app adds music to the finished ad.")
    + "\n"
    + _FORM_INSTRUCTIONS
    + "\nUse the person described in the scene's plan. Use the saved person's reference only "
    "if the scene calls for that person. The video form describes the picture and action. "
    f'Leave speech fields unused. Code supplies "{NO_CLIP_SPEECH}" when filming.\n'
    + _CLOSING_INSTRUCTIONS
)


def instructions_for(scene: Scene, *, still_shot: bool = False, owner_remake: bool = False) -> str:
    """The scene agent's instructions and advice for the kind of scene it owns."""
    checking = playbooks.read("checking")
    remake = (OWNER_REMAKE,) if owner_remake else ()
    fixed = INSTRUCTIONS
    if scene.kind == Scene.Kind.SILENT:
        from .silent import instructions_for_start

        fixed = instructions_for_start(scene)
    elif scene.sound == "music":
        fixed = MUSIC_ONLY_INSTRUCTIONS
    elif scene.on_screen and scene.kind == Scene.Kind.BROLL:
        fixed = (
            _opening("H3 makes its picture and voice together.")
            + "\n"
            + _FORM_INSTRUCTIONS
            + _SPOKEN_LINE
            + BROLL_CODE_LINES
            + _CLOSING_INSTRUCTIONS
        )
    advice: tuple[str, ...]
    if scene.on_screen == "talking" or (not scene.on_screen and scene.kind == Scene.Kind.TALKING):
        advice = (playbooks.read("talking-scene"), playbooks.read("people"))
    elif scene.on_screen == "product" or (
        not scene.on_screen and (still_shot or scene.kind == Scene.Kind.SILENT)
    ):
        advice = (playbooks.read("product-shot"),)
    else:
        advice = (playbooks.read("people"),)
    if scene.on_screen:
        fixed += (
            "\n\nFollow your scene's description for who appears and what happens. "
            "Use the ad's saved person only when your scene says they appear."
        )
    if can_redraw_shop_model(scene):
        fixed += (
            " When the plan and instruction name a shop model photo to redraw, pick it with "
            "whole_shop_model true. Draw it tall, keeping the person, clothes, setting and "
            "product. Keep the face out of frame when possible and film from the starting "
            "picture alone. If the picture safety filter refuses that redraw, leave the model "
            "photo out and draw the same action with a hand or faceless person using other "
            "product references."
        )
    instructions = "\n\n".join((fixed, STEP_LINE, *remake, *advice, checking))
    if scene.kind == Scene.Kind.SILENT:
        return instructions
    return presenter_words(scene.job.person_gender).render(instructions)
