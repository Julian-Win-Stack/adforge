"""Run the Producer's own scene steps using the saved runs that the cards read."""

from collections.abc import Sequence
from typing import Any

from django.db import transaction
from django.db.models import Q
from pydantic import BaseModel, Field

from chat import messages
from chat.models import Attachment
from gateway.models import ModelCall
from gateway.types import Image
from jobs import cast as ad_cast
from jobs import library_items, scene_pictures, scene_references, work
from jobs.library import library_of
from jobs.models import PLAN_CHOICES, Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.picture_rules import OPEN_RULE, SIDE_RULE
from jobs.plan_form import CastName

from . import hard_list, one_agent_changes, scene_agent
from .loop import Refused
from .models import AskedChangeFiling, ToolCall
from .producer_common import AdTool, _a_checked_scene, _a_planned_scene
from .producer_pictures import library_ancestry
from .producer_scenes import _start_step
from .scene_agent import lifecycle, page_views
from .scene_agent.draw_starting_picture import (
    DRAW_PURPOSE,
    DrawRequestInterrupted,
    Pick,
    ProsePicture,
    draw_starting_picture,
    result,
)

MAKING_STEPS = (
    SceneStep.Kind.DRAW_SCENE_PICTURE,
    SceneStep.Kind.END_SCENE_PICTURE,
    SceneStep.Kind.FILM_SCENE,
)


def locked_scene(call: ToolCall, number: int, *, ad: int | None, needs_clip: bool = True) -> Scene:
    """Read the current scene while holding the ad lock, even across an edit or replan."""
    read_scene = _a_checked_scene if needs_clip else _a_planned_scene
    scene = read_scene(call, number, ad=ad)
    Job.objects.select_for_update().get(pk=scene.job_id)
    locked = read_scene(call, number, ad=ad)
    if locked.pk != scene.pk:
        raise Refused("The scene changed. Read the current plan and choose its scene.")
    return locked


def require_idle_scene(scene: Scene) -> None:
    if scene.steps.filter(kind__in=MAKING_STEPS, status=SceneStep.Status.RUNNING).exists():
        raise Refused(f"Scene {scene.number} already has work in progress. Wait for its result.")


def starting_picture(scene: Scene, number: int | None) -> ProducedItem:
    """Use a finished starting picture from this scene whose saved inputs still match."""
    pictures = scene.produced.filter(
        kind=ProducedItem.Kind.STARTING_PICTURE, step__status=SceneStep.Status.FINISHED
    ).exclude(file="")
    picture = (
        pictures.filter(pk=number).first()
        if number is not None
        else pictures.order_by("-created_at", "-pk").first()
    )
    if picture is None:
        if number is not None:
            raise Refused("Name a finished starting picture from this scene.")
        raise Refused("Draw or fit a starting picture for this scene first.")
    if not scene_pictures.matches(picture, scene):
        raise Refused("The starting picture is out of date. Draw or fit a new one.")
    return picture


def open_run(scene: Scene) -> SceneAgentRun | None:
    """The unfinished run of scene work that the Producer itself started."""
    return (
        SceneAgentRun.objects.filter(
            agent_fix__step__scene=scene,
            agent_fix__step__kind__in=MAKING_STEPS,
            finished_at__isnull=True,
        )
        .select_related("agent_fix")
        .order_by("-created_at", "-pk")
        .first()
    )


def run_inputs(scene: Scene) -> dict[str, Any]:
    return {**lifecycle._row(scene), **{field: getattr(scene, field) for field in PLAN_CHOICES}}


def record_run_edit(
    work: SceneAgentRun | AskedChangeFiling, before: dict[str, Any], scene: Scene
) -> None:
    """Remember a direct edit so the agent can choose a take from before it."""
    after = run_inputs(scene)
    owner_replaced_line = before["owner_words"] != after["owner_words"]
    for name, value in after.items():
        if before[name] == value or (owner_replaced_line and name in {"line", "owner_words"}):
            continue
        original, last = work.scene_edits.get(name, (before[name], before[name]))
        work.scene_edits[name] = [original if before[name] == last else before[name], value]
    work.save(update_fields=["scene_edits"])


def start_making_step(
    call: ToolCall,
    scene: Scene,
    kind: SceneStep.Kind,
    *,
    run: SceneAgentRun | None,
    note: str,
    picture: ProducedItem | None = None,
    enqueue: bool = True,
    filing: AskedChangeFiling | None = None,
) -> SceneStep:
    """Queue work while holding the ad lock. The run keeps its first step as its anchor."""
    require_idle_scene(scene)
    step = _start_step(
        call,
        scene,
        kind,
        busy=f"Scene {scene.number} already has work in progress.",
        note=note,
        picture=picture,
        enqueue=enqueue,
    )
    if run is None:
        run = scene_agent.current_run(scene_agent.started(step))
        if filing is not None:
            one_agent_changes.attach_filing(run, filing)
    call.agent_fix = run.agent_fix
    call.scene_run = run
    call.save(update_fields=["agent_fix", "scene_run"])
    return step


class LibraryPick(BaseModel):
    library_item: int = Field(description="The number of a photo in the ad's library.")
    take: str = Field(description="What to take from this photo.")


class EarlierPicturePick(BaseModel):
    picture: int = Field(description="The number returned when an earlier scene picture was made.")
    take: str = Field(description="What to take from this picture.")


class CastPick(BaseModel):
    person: CastName = Field(description="The cast member's name.")
    take: str = Field(description="What to take from the cast member's portrait.")


class DrawScenePicture(AdTool):
    __doc__ = (
        "Draw a scene's starting picture in the background. The answer arrives with the "
        "picture and its check findings. Send draws for independent scenes in the same turn. "
        "Code adds the ad's product photos and labels the references. Give the picture in your "
        f"own words, including what's visible at the start. {SIDE_RULE} {OPEN_RULE}"
    )

    name = DRAW_PURPOSE
    scene: int
    description: str = Field(description="The picture in your own words.")
    picks: list[LibraryPick | EarlierPicturePick | CastPick] = Field(default_factory=list)

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            started = call.scene_steps.filter(kind=SceneStep.Kind.DRAW_SCENE_PICTURE).first()
            if started is None:
                locked = locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
                require_idle_scene(locked)
                run, filing = one_agent_changes.run_for_work(call, locked, open_run(locked))
                if run is not None and run.starting_pictures >= run.starting_picture_limit:
                    raise Refused(lifecycle.picture_tries_used_up(run, "starting"))
                self.references(locked)
                start_making_step(
                    call,
                    locked,
                    SceneStep.Kind.DRAW_SCENE_PICTURE,
                    run=run,
                    note=self.description,
                    filing=filing,
                )
        return f"Started scene {self.scene}'s starting picture. You'll see it when it's ready."

    def references(self, scene: Scene) -> tuple[list[Pick], tuple[tuple[ProducedItem, str], ...]]:
        originals = {item.number for item in library_items.originals(scene.job)}
        library_picks = [pick for pick in self.picks if isinstance(pick, LibraryPick)]
        earlier_picks = [pick for pick in self.picks if isinstance(pick, EarlierPicturePick)]
        cast_picks = [pick for pick in self.picks if isinstance(pick, CastPick)]
        named = {pick.library_item for pick in library_picks}
        if missing := sorted(named - originals):
            raise Refused(
                f"Library photos {', '.join(map(str, missing))} are unavailable for this ad. "
                "Choose existing photos from the ad's library."
            )
        if scene_references.excluded_among(scene, named):
            raise Refused("The owner excluded a picked photo. Choose another library photo.")
        hard_list.refuse_part_picture_elsewhere(scene, list(named))
        hard_list.refuse_how_to_photo(scene.job, list(named))

        session_id = scene.job.session_id
        if session_id is None:
            raise Refused("Draw the scene's starting picture in its ad's chat.")
        earlier = (
            ProducedItem.objects.filter(job__session_id=session_id)
            .exclude(file="")
            .filter(
                Q(
                    kind__in=[ProducedItem.Kind.STARTING_PICTURE, ProducedItem.Kind.END_PICTURE],
                    step__status=SceneStep.Status.FINISHED,
                )
                | Q(kind=ProducedItem.Kind.SCENE_ROOM, job=scene.job)
            )
        )
        by_number = earlier.in_bulk({pick.picture for pick in earlier_picks})
        if missing := sorted({pick.picture for pick in earlier_picks} - by_number.keys()):
            raise Refused(
                f"No finished scene pictures {', '.join(map(str, missing))} in this chat. "
                "Use the picture number returned for a finished draw."
            )
        if by_number:
            library = {item.number: item for item in library_of(scene.job)}
            ancestry = library_ancestry(
                scene.job, library, {item.file for item in by_number.values()}
            )
            if scene_references.excluded_among(scene, ancestry):
                raise Refused(
                    "The owner excluded a photo used to make that picture. Use another picture."
                )
            hard_list.refuse_part_picture_elsewhere(scene, ancestry)
            hard_list.refuse_how_to_photo(scene.job, ancestry)
        if any(not pick.take.strip() for pick in self.picks):
            raise Refused("Say what to take from each reference photo or picture.")

        planned = [
            number for number in dict.fromkeys(scene.job.product_photos) if number in originals
        ]
        excluded = set(scene_references.excluded_among(scene, planned))
        picks = [Pick(item=pick.library_item, take=pick.take) for pick in library_picks]
        picks.extend(
            Pick(item=number, take="The ad's product. Match its design, colours and lettering.")
            for number in planned
            if number not in named and number not in excluded
        )
        portraits = ad_cast.scene_portraits(scene)
        cast_names = {member.name for member in ad_cast.members(scene.job)}
        directions = {pick.person: pick.take for pick in cast_picks}
        if unknown := directions.keys() - cast_names:
            names = ", ".join(sorted(unknown))
            raise Refused(f"No cast members named {names}. Choose names from the plan.")
        for name in directions.keys() - portraits.keys():
            if portrait := ad_cast.portrait(scene.job, name):
                portraits[name] = portrait
        required = set(ad_cast.visible(scene)) if scene.people is not None else set()
        missing_people = (required | directions.keys()) - portraits.keys()
        if missing_people:
            names = ", ".join(sorted(missing_people))
            raise Refused(
                f"Use create_person before drawing this scene. Missing portraits: {names}."
            )
        carried = [(by_number[pick.picture], pick.take) for pick in earlier_picks]
        carried.extend(
            (
                item,
                f"Match the face and appearance of cast member {name}. " + directions.get(name, ""),
            )
            for name, item in portraits.items()
        )
        if len(picks) + len(carried) > page_views.MOST_PICTURES:
            raise Refused(
                f"The picture model takes at most {page_views.MOST_PICTURES} reference photos, "
                "including the product photos, cast portraits and place. Remove some of your picks."
            )
        return picks, tuple(carried)


def draw(step: SceneStep) -> ProducedItem:
    if (
        step.prompt
        and not step.tool_call.model_calls.filter(
            purpose=DRAW_PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="file"
        ).exists()
    ):
        raise DrawRequestInterrupted
    tool = DrawScenePicture.model_validate(step.tool_call.arguments)
    picks, earlier = tool.references(step.scene)
    return draw_starting_picture(
        step.tool_call,
        ProsePicture(description=tool.description),
        picks,
        step=step,
        earlier=earlier,
    )


def finished(step: SceneStep, made: ProducedItem | None) -> str:
    assert made is not None
    return f"Scene {step.scene.number}'s starting picture is ready. {result(made).text}"


def pictures(_step: SceneStep, made: ProducedItem | None) -> Sequence[Image]:
    assert made is not None
    return result(made).pictures


def shown(step: SceneStep, made: ProducedItem | None) -> list[messages.AttachedFile]:
    assert made is not None
    if step.scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists():
        return []
    return [
        messages.AttachedFile(
            Attachment.Kind.PICTURE, made.file, step.scene.number, work.version_label(made)
        )
    ]
