"""Shared guidance for checking and editing saved scenes, based on their place in the ad."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass

from jobs.presenter_words import presenter_words

from .models import Job, Scene
from .owner_direction import OWNER_WORDS_RULE
from .pace import FIXED_WORDS_PER_SECOND, HOOK_POINT_SECONDS, words_said_in
from .picture_rules import HOW_TO_METHOD_ONLY
from .plan_rules import LENS_FIRST_OR_LAST, MIDDLE_IS_BROLL

BROLL_SELLS_RULE = (
    "Every B-roll scene does something with the product that sells it: a hand only holding, "
    "placing, setting down, standing up or pointing at the product isn't B-roll, except a "
    "still shot of it when the line is about exactly where it fits or how it looks, or the "
    "product held next to its result on her body, for contents used on the body."
)


CONTENTS_RULE = (
    "When the product holds contents that come out of it, such as a cream, balm, lotion, "
    "serum, gel, foam, makeup, cleanser, liquid, powder, glue or drink mix, a scene, talking "
    "or B-roll, shows the contents only coming out of the product or already finished, "
    "never changing in between: never rubbed, spread, massaged, blended or lathered, never "
    "soaking or sinking in, melting, softening, dissolving, mixing in, foaming up, drying "
    "or setting, even when a page photo or video shows that change. Coming out: pumped, "
    "squeezed, scooped, poured or sprinkled out, or lifted out on a fingertip or spatula; "
    "that coming out is the movement. Fingers never work the contents once they are out. "
    "Finished: the result where it was used, as a page photo shows it, or the drink already "
    "mixed, the glue already set. A result shows only where the product touched. On the "
    "body, the applied spot looks visibly different from the rest, with the glow, sheen, "
    "tint or film the page photo shows, and the shot is framed on that spot so the viewer "
    "can tell where it was applied; never the product held next to plain, untouched skin. "
    "No pointing at the spot. In a finished scene the hand moves the product, the glass "
    "or a spoon, never the contents. A scene shows only one of the two: its starting "
    "picture and its end picture show the contents in the same state, both coming out or "
    "both finished. When the line needs both, give each its own B-roll scene, back to back, "
    "joined by a cut. Wiping or scrubbing a mark off a surface with a cleaner is the result "
    "happening, not the contents changing, and stays allowed. A pour of a drink or sauce, "
    "spreading as it lands, is coming out and stays allowed. For contents used on the body, "
    "a B-roll scene films, in this order: the finished spot, as above, with the product in "
    "one hand and her free hand near the spot, never rubbing it; the contents coming out "
    "onto a fingertip, palm or applicator; otherwise the scene is a talking scene. A "
    "talking scene shows that finished spot or the contents coming out, never the applying. "
    "Before and after pictures of bodies or skin stay banned."
)


RESULT_SHOWN = (
    "A B-roll scene may show a result the page states in words, where the product touched."
)


BROLL_ONE_ACTION_INSTRUCTIONS = """\
A B-roll scene films one action: one movement of the product in real use, on the same \
topic as its line; it need not act out the line's words. When the page or the line lists \
steps for using the product, film only the main step, the one that shows it working, such \
as the cloth wiping a stain away rather than spraying, waiting and rinsing. This holds \
even for steps that flow into each other with no pause: the video skips the middle of a \
chain of movements, so film only the main one. A finishing step that isn't the product \
doing its job, such as rinsing, flushing, drying or putting it away, never gets a B-roll \
scene of its own: the voice says it over the main step's scene, or the person says it to \
camera. Putting the product on or taking it off, attaching, fitting or adjusting it is a \
movement of its own: a scene films it or what comes after it, never both. A hand never \
turns, flips or spins the product, and it never spins by itself, to show it or another \
side of it: the side facing the camera when the scene starts faces it when the scene \
ends, even after a drop or fall. The only turn filmed is one the page says is part of \
using it. To show another side, such as the front and the back, give that side its own \
B-roll scene that starts on it. Never show a side or part no photo shows. Write what the \
scene shows with one verb for what moves, such as "a hand pours the sauce", never two \
joined by "and" or "then", such as "lifts and pours". A part the page says happens while \
doing it stays, joined by "while". The action is what a hand or the product does. A \
camera movement may accompany that action; it does not replace it. Still pick only ONE \
action. Write that one action the way the page words it. If the page says something \
happens while doing it, keep that part.
"""


HOOK_AIM_WORDS = 20


HOOK_MOST_WORDS = 26


HOOK_WORDS = (
    "Its first sentence lands the problem or the result in about "
    f"{words_said_in(HOOK_POINT_SECONDS, FIXED_WORDS_PER_SECOND)} words, so the viewer hears "
    f"it within {HOOK_POINT_SECONDS} seconds. The whole hook aims for about {HOOK_AIM_WORDS} "
    "words and is always a finished thought that says what it set up, never trailing off or "
    f"left hanging; when it needs more words to finish, it uses up to {HOOK_MOST_WORDS} words."
)


LINE_SELLS = (
    'A line never narrates what her hands do in the scene, move by move, such as "I twist '
    'off the cap and pour it in": the picture already shows that. Instead it says why the '
    "product is worth having: what it does for her, or her feeling about it. Saying how "
    "it's used is fine when that itself sells it, such as how quick or easy it is. "
)


SPOKEN_LINE_RULE = (
    "Every talking line sounds like a real person telling a friend about something she "
    "found, out loud. Keep the same facts, numbers and product name as the page or the "
    "shop owner states them; add nothing about the product that they don't say. Use "
    "everyday spoken words, never in the page's marketing copy; contractions are fine. "
    "Use two short sentences, or a sentence and a short fragment, with a turn between "
    "them: the setup or problem, then her reaction or the payoff. At least two of these "
    'appear: a short spoken opener ("Okay,", "So,", "Look,", "Honestly,", varied, not in '
    "every line); her own opinion or feeling, which needs no source; pointing at the "
    'product as "this". Say it from her side ("I", "my"), not as a product claim. No '
    "question to the viewer unless she'd really ask it. Spell numbers out as words; "
    "keep the product name exactly as stated, including any digits in its name. " + LINE_SELLS
)


HOOK_RULE = (
    "The hook does two things, in this order. First, the problem this product solves: the "
    "main problem the page, the product's videos or the shop owner name, said in her own words "
    "as her own everyday moment of it. Only when they name no problem does it open on the "
    "solution instead: the result they promise, said as her own moment of having it. That "
    "moment only fits this product: if another product could be swapped in and it would still "
    "work, it is too general. Then, in the same hook, she turns to the product as her answer to "
    'that moment: she points at it as "this", or says its name or the kind of thing it is, and '
    "says why it answers that moment: one fact from the page about how it does, or her own "
    'opinion such as "you need this". By the end of the hook the viewer has heard both the '
    "problem and that this product answers it. Never a stock filler phrase. The hook carries "
    "the feeling that fits it, such as fed up, then relieved. It never opens on the product's "
    "name and never asks the viewer a question."
)


KEEPS_THE_HOOK = "The first scene's line stays the hook. " + HOOK_RULE + " " + HOOK_WORDS


LAST_SCENE_LINE = (
    "The last scene's line has two beats. First the after: how it feels now, answering her "
    "hook. After a hook about her problem, that problem is gone, said in her own words; after "
    "a hook about a result, why she's won over. The after is her own feeling, or a result "
    "the page or the shop owner state, never one they don't. Where the product's effect "
    "lands decides what she says: for a feeling, such as a taste, a smell, relief or comfort, "
    "how it feels now; for a result on her where the product touched, such as her hair or "
    "her hands, the result she shows with her free hand, never a result on skin; for a "
    "result on a thing, such as a clean couch or fresh coffee, that result. Then the ask: it "
    "says the selected option's price only when the page gives it and the owner hasn't "
    "asked to leave it out, and asks the viewer to "
    "get it, said casually the way a friend recommends something, not as an announcement and "
    "never opening with the price; when the ad has a brand, the ask says it. A made-up kind, "
    'for a hand soap: "And my hands? They just smell like... nothing. Honestly, twelve '
    'bucks, just get one."'
)


KEEPS_THE_LAST_SCENE = (
    "The last scene's line, the call to action, keeps its two beats. " + LAST_SCENE_LINE
)


NOT_A_CLAIM = (
    "The viewer's problem in everyday words, such as a phone dying halfway through the day, "
    'and the person\'s own opinion or excitement, such as "you need this" or "I\'m '
    'obsessed", are not product claims and need no source. Only facts about the product '
    "need the page or the shop owner: what it is, does or contains, what it costs and the "
    "results it gives, including that it solves the problem. A performance promise or an "
    'absolute, such as "instantly", "guaranteed" or "the world\'s number one", is a fact '
    "about the product and needs them too."
)


HAIR_TOOL_RULE = (
    "For a hair brush or styling tool, unless the shop owner says otherwise: when it is a "
    "one-sided brush (bristles on one face only, such as a detangling brush), in every scene "
    "where it works on her hair her face is in the shot, talking or with her voice off camera; "
    "the brush or her hand covers the part of the hair being done right now; and the hair it "
    "has already passed shows the result. She holds the brush the way it works: bristles into "
    "the hair and its back to the camera. When no page photo shows the brush's back, the scene "
    "films the result instead (she holds the brush and shows the finished hair), never the "
    "brush turned round. This rule never drops a use on her hair from the plan: plan the use "
    "the page shows, filmed this way. When the hair wraps around it (such as a round brush, a "
    "hot-air volumizer brush, a curler or a curling iron), never film the wrapping: she holds "
    "the product and shows the after effect, and the hair after looks clearly different from "
    "her hair in earlier scenes; that scene shows the result without filming it happening."
)


HOW_TO_METHOD = (
    "When the library has how-to photos, every scene that uses the product plans their "
    "method into its usage. " + HOW_TO_METHOD_ONLY
)


NO_FACE_RULE = (
    "A B-roll scene never shows her face: it may show any part of her body with the "
    "product, such as her hands, feet, legs, wrist or neck, and her voice speaks off camera. "
    "The one exception: a B-roll scene where a one-sided brush works on her hair shows her "
    'face ("has face"), her voice still off camera.'
)


ACTION_IN_NO_OTHER_SCENE = (
    "a B-roll scene's action is in no other scene, though talking scenes may share one, such "
    "as the first and the last scene both showing the product to the lens."
)


# A B-roll scene's rules, in the order they are said.
BROLL_RULES = (
    BROLL_SELLS_RULE,
    BROLL_ONE_ACTION_INSTRUCTIONS.strip(),
    ACTION_IN_NO_OTHER_SCENE[0].upper() + ACTION_IN_NO_OTHER_SCENE[1:],
    RESULT_SHOWN,
    HOW_TO_METHOD,
    LENS_FIRST_OR_LAST,
)
# Every scene's rules, whatever its kind and place.
EVERY_SCENE_RULES = (CONTENTS_RULE, HAIR_TOOL_RULE)
# A talking scene between the first and the last.
MIDDLE_TALKING_RULES = (MIDDLE_IS_BROLL,)
# The rules here that are whole-plan rules too: a step told the whole-plan rules, such as
# the producer, leaves them out of the per-scene ones so it isn't told them twice.
ALSO_WHOLE_PLAN_RULES = (LENS_FIRST_OR_LAST, MIDDLE_IS_BROLL)


@dataclass(frozen=True)
class Place:
    """Where a scene is in the ad, and whether it is B-roll."""

    number: int
    broll: bool


def rules_for(places: Iterable[Place], scenes: int, *, leave_out: Collection[str] = ()) -> str:
    """The rules of the scenes at `places` in an ad of `scenes` scenes, each group said once
    with the scenes it is for, leaving out the rules in `leave_out` (a step that already
    carries one in its own words). Blank only when `places` is empty."""
    places = list(places)
    numbers = sorted({place.number for place in places})
    broll = [place.number for place in places if place.broll]
    middle_talking = [
        place.number for place in places if not place.broll and 1 < place.number < scenes
    ]
    groups: list[tuple[str, tuple[str, ...]]] = []
    if numbers:
        groups.append(("Any scene", EVERY_SCENE_RULES))
    if 1 in numbers:
        groups.append(("Scene 1, the hook", (KEEPS_THE_HOOK,)))
    if scenes in numbers:
        groups.append((f"Scene {scenes}, the last scene", (KEEPS_THE_LAST_SCENE,)))
    if broll:
        groups.append((_scenes_named(broll, "a B-roll scene"), BROLL_RULES))
    if middle_talking:
        groups.append(
            (_scenes_named(middle_talking, "a middle talking scene"), MIDDLE_TALKING_RULES)
        )
    return _said(groups, leave_out)


def rules_by_place(*, leave_out: Collection[str] = ()) -> str:
    """Every place's rules, for a step that can write or change any scene: the producer."""
    return _said(
        [
            ("Any scene", EVERY_SCENE_RULES),
            ("The first scene, the hook", (KEEPS_THE_HOOK,)),
            ("The last scene", (KEEPS_THE_LAST_SCENE,)),
            ("A B-roll scene", BROLL_RULES),
            ("A talking scene between the first and the last", MIDDLE_TALKING_RULES),
        ],
        leave_out,
    )


def _scenes_named(numbers: list[int], kind: str) -> str:
    if len(numbers) == 1:
        return f"Scene {numbers[0]}, {kind}"
    listed = ", ".join(str(number) for number in numbers[:-1])
    return f"Scenes {listed} and {numbers[-1]}, each {kind}"


def _said(groups: list[tuple[str, tuple[str, ...]]], leave_out: Collection[str]) -> str:
    said = []
    for who, rules in groups:
        kept = [rule for rule in rules if rule not in leave_out]
        if kept:
            said.append(f"{who}: " + " ".join(kept))
    if not said:
        return ""
    return (
        "Keep each scene's rules for its place in the ad.\n"
        + OWNER_WORDS_RULE
        + "\n"
        + "\n".join(said)
    )


def scene_rules_of(job: Job, scenes: Iterable[Scene], *, leave_out: Collection[str] = ()) -> str:
    """The rules of `job`'s `scenes` by their places in its ad."""
    return presenter_words(job.person_gender).render(
        rules_for(
            [Place(scene.number, scene.kind == Scene.Kind.BROLL) for scene in scenes],
            job.scenes.count(),
            leave_out=leave_out,
        )
    )
