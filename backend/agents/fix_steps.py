"""The order for fixing a clothes ad's product that came out wrong in a shot, and which of the steps
the shot has taken (spec #2194, solution F). The Producer ticks a step on its film request. What is
told is read from the saved takes, so it holds after the conversation is summarised. It is all told
as the order to try: nothing here refuses a call (AGENTS.md)."""

from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator

from jobs import auto_fix
from jobs.clip_judge import FIRST_CHECKS
from jobs.clothes_ad import END_PICTURE, STILL, ZOOM_IN, makes_clothes_ad, read_fix_step
from jobs.models import BEFORE_FIX_STEP, AgentFixTry, ProducedItem, Scene, SceneStep
from jobs.picture_rules import CLOTHES_AD_STAY_IN_PLACE

from . import one_agent_note
from .models import AskedChangeFiling

# Each step's words, read in the steps note, in the film request's box and in the shot's list.
STEP_WORDS = {
    STILL: "the product does not move: the body under it stays in place",
    END_PICTURE: "an end picture, with the action changed to fit it",
    ZOOM_IN: "zoom in, so the product appears bigger",
}
# What each step needs of the starting picture, read before its take is filmed.
PICTURE_FOR_STEP = {
    STILL: (
        "Keep the starting picture when the person in it is already at rest. When it shows a "
        "movement under way, draw it again with them at rest first."
    ),
    END_PICTURE: (
        "Draw the starting picture again first when the new action starts from a different pose. "
        "Otherwise keep it and make only the end picture."
    ),
    ZOOM_IN: (
        "This always needs a new, closer starting picture first. When the plan still says the shot "
        "is wide, change its distance there before drawing it."
    ),
}
type FixStep = Annotated[Literal[1, 2, 3] | None, BeforeValidator(read_fix_step)]
FIX_STEP_BOX = (
    "Only in a clothes ad, on a take that fixes a product that came out wrong in this shot: which "
    "fix step this take is. "
    + " ".join(f"{number}: {words}." for number, words in STEP_WORDS.items())
    + " The app keeps how each step went and lists it after every take of the shot. Null for any "
    "other take and in every other ad."
)
FIX_STEPS = "\n".join(
    (
        "To fix a product that comes out wrong in this shot, go in this order, before trying a "
        "different scene. Say in fix_step which step each take is.",
        "First: is the starting picture right? If not, fix the picture.",
        *(
            f"{number}. {words[0].upper()}{words[1:]}. {PICTURE_FOR_STEP[number]}"
            for number, words in STEP_WORDS.items()
        ),
    )
)
DRAW_AT_REST = (
    "Scene {scene} was planned with movement, so its starting picture shows a movement under way. "
    "Before the person is filmed staying still, the picture is drawn again with them at rest: a "
    "person held in the middle of a movement looks like a paused video. A picture that already "
    "shows them at rest stays."
)
DRAW_CLOSER = (
    "Scene {scene}'s starting picture was not drawn for a close shot. Before the shot is zoomed "
    "in, a closer picture is drawn: the video model can only guess the details a picture from "
    "further away does not show. A picture that already shows the product that close stays."
)
DISTANCE_KEPT = (
    "Scene {scene}'s distance in the plan is still wide, because its picture was drawn from that. "
    "Change it in the plan when you draw the closer picture."
)
# After the shop owner's complaint, when the picture had to change: the steps are for the video.
PICTURE_FIRST = (
    "Settle the starting picture first and film the shot from it as planned. The steps are for a "
    "video that still comes out wrong."
)
ALL_TAKEN = "keep the best take and tell the shop owner what is still off"

# How a step went, in the shot's list.
NOT_TRIED = "not tried"
TRIED = "tried, {outcome}"
PLANNED = "taken, the shot was planned this way"
PASSED = "passed"
FAILED = "failed: {words}"


def is_close(distance: str | None) -> bool:
    return distance in ("close", "detail")


def failed_for_the_product(clip: ProducedItem) -> bool:
    checks = (clip.ruling or {}).get("checks") or {}
    return any(checks.get(name) == "fail" for name in FIRST_CHECKS)


def tick(scene: Scene, step: int, *, picture: ProducedItem | None = None) -> str:
    """Make the locked scene's boxes say what this take makes of the shot, and give what its film
    request is told at once. `picture` is the starting picture it is filmed from."""
    if not makes_clothes_ad(scene.job):
        return ""
    told = ""
    if _drawn_moving(scene, step):
        told = f"\n\n{DRAW_AT_REST.format(scene=scene.number)}\n{CLOTHES_AD_STAY_IN_PLACE}"
    if step == ZOOM_IN and picture is not None and not is_close(_drawn_for(picture)):
        told = f"\n\n{DRAW_CLOSER.format(scene=scene.number)}"
    if step == END_PICTURE:
        scene.ends_on_end_picture = "yes"
    elif step == ZOOM_IN and not is_close(scene.distance):
        if scene.keeps_footage_at_any_distance(
            scene.ends_on_end_picture, scene.saved_person_in_shot
        ) and not _drawn_from_a_distance(picture):
            scene.distance = "close"
        elif scene.distance:
            # Another distance would put the picture, and the clip filmed from it, out of date.
            told += f"\n\n{DISTANCE_KEPT.format(scene=scene.number)}"
    scene.save(update_fields=["ends_on_end_picture", "distance"])
    return told


def _drawn_moving(scene: Scene, step: int) -> bool:
    """Whether `step` holds still a person the plan had drawn in the middle of a movement."""
    return (
        step in (STILL, END_PICTURE)
        and scene.ends_on_end_picture == "no"
        and one_agent_note.is_people_shot(scene)
    )


def _drawn_for(picture: ProducedItem) -> str | None:
    """The distance the shot had when `picture` was first drawn, or None when none was kept. A
    picture reused from another scene, or edited, shows what the one it came from shows."""
    while picture.step is not None and (source := picture.step.made_from or picture.step.picture):
        picture = source
    return picture.step.scene_choices().get("distance") if picture.step is not None else None


def _drawn_from_a_distance(picture: ProducedItem | None) -> bool:
    return (
        picture is not None
        and picture.step is not None
        and bool(picture.step.plan_choices.get("distance"))
    )


def after_take(scene: Scene, take: AgentFixTry, *, tries_left: bool) -> tuple[str, bool]:
    """What the note after a take says about the steps, and whether it says what to do next, in
    place of today's advice. The steps themselves go only to a close shot whose product came out
    wrong; the shot's list also once any step is on record."""
    if not makes_clothes_ad(scene.job):
        return "", False
    wrong = take.clip is not None and failed_for_the_product(take.clip)
    steps = FIX_STEPS if wrong and _films_close(scene, take) else ""
    takes = _takes(scene)
    if not steps and not any(ticked(each) for each in _gave_clips(takes)):
        return "", False
    told = "\n".join(part for part in (steps, steps_taken(scene, takes)) if part)
    if wrong:
        upcoming = _next(scene, takes)
        if tries_left or upcoming == ALL_TAKEN:
            told += f" Next: {upcoming}."
    return told, wrong


def answers_the_owner(scene: Scene) -> bool:
    """Whether the shop owner saying the product looks wrong in this scene brings the steps: a
    clothes ad's shot that is filmed, not a words page or the owner's own footage."""
    return (
        makes_clothes_ad(scene.job) and scene.kind != Scene.Kind.TEXT and scene.owner_video is None
    )


def after_the_look_check(
    scene: Scene, filing: AskedChangeFiling, *, picture_changes: bool = False
) -> str:
    """What the Producer is told once it found the look line right for the shop owner's change
    `filing`: the steps, and how the shot's went. `picture_changes` when its answer had the
    starting picture fixed, which comes before any step."""
    takes = _takes(scene)
    since = [
        take
        for take in takes
        if take.tool_call.scene_run and take.tool_call.scene_run.asked_filing_id == filing.pk
    ]
    step = _next_step(scene, takes, since)
    told = f"{FIX_STEPS}\n{steps_taken(scene, takes)}"
    if picture_changes:
        return f"{told} {PICTURE_FIRST} Next then: {_named(step)}."
    at_rest = f" {DRAW_AT_REST.format(scene=scene.number)}" if _drawn_moving(scene, step) else ""
    return f"{told} Next: {_named(step)}.{at_rest}"


def next_after_last_take(scene: Scene) -> str:
    """What comes next for a shot that is on the fix steps and whose last take's product came out
    wrong, or nothing."""
    if not makes_clothes_ad(scene.job):
        return ""
    takes = _takes(scene)
    filmed = _gave_clips(takes)
    last = filmed[-1] if filmed else None
    if (
        last is None
        or last.clip is None
        or not failed_for_the_product(last.clip)
        or not (_films_close(scene, last) or any(ticked(take) for take in filmed))
    ):
        return ""
    run = one_agent_note.latest_run(scene)
    if run is not None and run.asked_filing_id and last.tool_call.scene_run_id != run.pk:
        # The shop owner's change starts the shot's tries again.
        return ""
    return _next(scene, takes)


def _gave_clips(takes: Sequence[AgentFixTry]) -> list[AgentFixTry]:
    """A step whose filming gave no clip isn't taken: nothing was learned from it."""
    return [take for take in takes if take.clip is not None]


def ticked(take: AgentFixTry) -> int | None:
    return read_fix_step(take.tool_call.arguments.get("fix_step"))


def _films_close(scene: Scene, take: AgentFixTry) -> bool:
    return is_close(scene.distance) or ticked(take) == ZOOM_IN


def _takes(scene: Scene) -> list[AgentFixTry]:
    """Every take of the shot, oldest first, with those that gave no clip."""
    return list(
        AgentFixTry.objects.filter(agent_fix__step__scene=scene, tool_call__tool="film")
        .select_related("tool_call__scene_run", "clip")
        .prefetch_related("tool_call__scene_steps")
        .order_by("pk")
    )


def steps_taken(scene: Scene, takes: Sequence[AgentFixTry]) -> str:
    """Each step of the shot and how it went."""
    planned = _planned_with_steps(scene, takes)
    lines = []
    for number in STEP_WORDS:
        outcomes = [_outcome(take) for take in _gave_clips(takes) if ticked(take) == number]
        if outcomes:
            said = "; ".join(TRIED.format(outcome=outcome) for outcome in outcomes)
        elif planned is not None and number != ZOOM_IN:
            filmed = [_outcome(take) for take in _gave_clips(planned) if ticked(take) is None]
            said = ", ".join([PLANNED, *filmed[-1:]])
        else:
            said = NOT_TRIED
        lines.append(f"Step {number}: {said}.")
    return f"Fix steps of scene {scene.number} so far. " + " ".join(lines)


def _next(scene: Scene, takes: Sequence[AgentFixTry]) -> str:
    return _named(_next_step(scene, takes, _since_the_owners_change(takes)))


def _next_step(scene: Scene, takes: Sequence[AgentFixTry], since: Sequence[AgentFixTry]) -> int:
    """The step to take next, past the last one when all are taken. `since` is the takes filmed
    for the shop owner's latest change."""
    step = _taken(scene, takes) + 1
    if step not in STEP_WORDS:
        # Steps used up before the shop owner's latest change don't end the tries it gave.
        step = _taken(scene, since) + 1
    return step


def _named(step: int) -> str:
    return f"step {step}, {STEP_WORDS[step]}" if step in STEP_WORDS else ALL_TAKEN


def _taken(scene: Scene, takes: Sequence[AgentFixTry]) -> int:
    """The furthest step the shot has taken, or 0."""
    planned = END_PICTURE if _planned_with_steps(scene, takes) is not None else 0
    return max([planned, *(ticked(take) or 0 for take in _gave_clips(takes))])


def _since_the_owners_change(takes: Sequence[AgentFixTry]) -> Sequence[AgentFixTry]:
    filings = [
        take.tool_call.scene_run.asked_filing_id if take.tool_call.scene_run else None
        for take in takes
    ]
    latest = next((filing for filing in reversed(filings) if filing is not None), None)
    return takes if latest is None else takes[filings.index(latest) :]


def _planned_with_steps(scene: Scene, takes: Sequence[AgentFixTry]) -> Sequence[AgentFixTry] | None:
    """The takes filmed while the plan itself made the shot close and ending on an end picture, or
    None when it never did. Ticking step 2 or 3 changes those boxes, so later takes say nothing
    about the plan. Before any take, the plan is the scene's own boxes."""
    if not takes:
        return [] if _stays_close(scene.said_boxes()) else None
    planned = []
    was_wide = False
    for take in takes:
        boxes = _planned_boxes(take)
        # A shot made close in the plan for step 3's closer picture wasn't planned close.
        if _stays_close(boxes) and not (was_wide and ticked(take) == ZOOM_IN):
            planned.append(take)
        was_wide = was_wide or not is_close(boxes.get("distance"))
        if ticked(take) in (END_PICTURE, ZOOM_IN):
            break
    return planned or None


def _stays_close(boxes: dict[str, Any]) -> bool:
    return boxes.get("ends_on_end_picture") == "yes" and is_close(boxes.get("distance"))


def _planned_boxes(take: AgentFixTry) -> dict[str, Any]:
    """The shot's two boxes at this take, as they were before its ticked step changed them."""
    for step in take.tool_call.scene_steps.all():
        if step.kind == SceneStep.Kind.FILM_SCENE:
            said: dict[str, Any] = step.said_boxes
            return said if ticked(take) is None else said.get(BEFORE_FIX_STEP, {})
    return {}


def _outcome(take: AgentFixTry) -> str:
    assert take.clip is not None
    ruling = take.clip.ruling or {}
    verdict = ruling.get("verdict")
    if verdict == "fail":
        return FAILED.format(words=" ".join(auto_fix.faults(ruling)).rstrip("."))
    return {"pass": PASSED, "unsure": "the check could not tell"}.get(str(verdict), "not checked")
