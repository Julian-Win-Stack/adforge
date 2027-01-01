"""Run the Producer's own scene steps using the saved runs that the cards read."""

from collections.abc import Sequence
from typing import Any, Literal

from django.db import transaction
from django.db.models import Exists, OuterRef, QuerySet
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    StrictInt,
    ValidationInfo,
    model_validator,
)

from chat.models import Message
from gateway.gateway import refused_everywhere
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Image
from jobs import (
    as_the_product,
    cut_and_send,
    draw_around,
    joined_pages,
    library_items,
    notices,
    owner_parts,
    photo_polish,
    product_edges,
    real_pictures,
    scene_pictures,
    scene_references,
)
from jobs import cast as ad_cast
from jobs.clothes_ad import makes_clothes_ad, makes_longer_shots
from jobs.library import LibraryEntry
from jobs.models import (
    PLAN_CHOICES,
    PRODUCT_FRAME_CHOICES,
    Job,
    ProducedItem,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.picture_rules import (
    BEFORE_FILM_FACT,
    CLOTHES_AD_PEOPLE_BEFORE_FILM,
    CLOTHES_AD_PEOPLE_FILM_FACT,
    CLOTHES_AD_STAY_BEFORE_FILM,
    CLOTHES_AD_STAY_FILM_FACT,
    DEC29_CLOTHES_AD_PEOPLE_BEFORE_FILM,
    DEC29_CLOTHES_AD_PEOPLE_FILM_FACT,
    JAN1_CLOTHES_AD_PEOPLE_BEFORE_FILM,
    JAN1_CLOTHES_AD_PEOPLE_FILM_FACT,
    OPEN_RULE,
    PACKAGING_FACT,
    PEOPLE_BEFORE_FILM,
    PEOPLE_FILM_FACT,
    SIDE_RULE,
)
from jobs.plan_form import PHOTO_DETAIL_FACT, REAL_PRODUCT_FACT, CastName
from jobs.scene_look import distance_line, setting_line
from jobs.scene_paths import can_redraw_shop_model

from . import (
    execution_boundary,
    hard_list,
    one_agent_changes,
    one_agent_note,
    plan_words,
    reusable_media,
    scene_agent,
    step_signals,
)
from .loop import Refused
from .models import PRODUCT_SHOT_AGENT, AskedChangeFiling, ToolCall
from .on_screen_gate import screened
from .producer_common import AdTool, _a_checked_scene, _a_planned_scene
from .producer_scenes import _start_step
from .scene_agent import lifecycle, page_views, product_flags
from .scene_agent.draw_starting_picture import (
    BARE_FIRST_FACT,
    DRAW_PURPOSE,
    DrawRequestInterrupted,
    Pick,
    ProsePicture,
    draw_starting_picture,
    refused_shop_models,
    result,
)
from .scene_agent.photos import REPLACEMENT_PHOTO, SelectedPhoto

MAKING_STEPS = (
    SceneStep.Kind.DRAW_SCENE_PICTURE,
    SceneStep.Kind.END_SCENE_PICTURE,
    SceneStep.Kind.FILM_SCENE,
)
DEFAULT_TAKE = "Match this picture."
# Code's own call for one shot of draw_product_shots (agents.product_shots).
PRODUCT_SHOT_TOOL = "draw_product_shot"
# A model fact, told where the Producer writes a drawing (ADR 0030).
LOOK_FACT = (
    "Code adds the shop's real photos of the product and the product's written look (the "
    "Product card's Look line) to every drawing of the product, so write where the product "
    "is, how it is held or worn and how big it is in the frame, and leave what it looks like "
    "to the look line: a look written again in other words gives the picture model two "
    "descriptions to choose from."
)
WEARER_TAKE = "Use their saved whole-person picture."
PERSON_ONLY = "This picture is for the person only: do not take the product from it."
WEARER_PICK_GUIDANCE = (
    "Pick each cast member who wears the product in this scene so a close or cropped shot "
    "comes from their saved whole-person picture."
)
CLIP_LIMIT_REACHED = (
    "All four clip tries of this scene have been used. Keep the best take that shows the "
    "scene's purpose, give up the scene and reshape the ad, or ask the shop owner. Only a "
    "change they ask for in this scene opens more tries."
)


class ClipTriesUsed(Refused):
    """The scene's four clip tries are used, and no owner's change opened more (#1130)."""

    def __init__(self) -> None:
        super().__init__(CLIP_LIMIT_REACHED)


def locked_scene(call: ToolCall, number: int, *, ad: int | None, needs_clip: bool = True) -> Scene:
    """Read the current scene while holding the ad lock, even across an edit or replan."""
    read_scene = _a_checked_scene if needs_clip else _a_planned_scene
    scene = read_scene(call, number, ad=ad)
    Job.with_dropped.select_for_update().get(pk=scene.job_id)
    locked = read_scene(call, number, ad=ad)
    if locked.pk != scene.pk:
        raise Refused("The scene changed. Read the current plan and choose its scene.")
    return locked


def require_idle_scene(scene: Scene) -> None:
    if scene.steps.filter(kind__in=MAKING_STEPS, status=SceneStep.Status.RUNNING).exists():
        raise Refused(f"Scene {scene.number} already has work in progress. Wait for its result.")


class SetOwnerPart(AdTool):
    """Save one part no product photo shows for the scenes that show it. Use the owner's
    description when given. The next draw or example film prepares and shares its picture.
    A scene holds one owner part; to change a saved part use correct_owner_part."""

    name = "set_owner_part"
    scenes: list[StrictInt] = Field(min_length=1, description="The scenes that show this part.")
    part: owner_parts.OwnerPart

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            for number in dict.fromkeys(self.scenes):
                scene = locked_scene(call, number, ad=self.ad)
                require_idle_scene(scene)
                if (
                    existing := owner_parts.owner_part(scene)
                ) is not None and existing != self.part:
                    raise Refused(
                        f"Scene {number} already holds {existing.what}. Use correct_owner_part "
                        "if the owner gave a correction to that part."
                    )
                owner_parts.assign_part(scene, self.part)
        return f"Saved {self.part.what} for the chosen scenes."


def finished_starting_pictures(scene: Scene) -> QuerySet[ProducedItem]:
    """Starting pictures kept by finished steps, newest first."""
    return (
        scene.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, step__status=SceneStep.Status.FINISHED
        )
        .exclude(file="")
        .order_by("-created_at", "-pk")
    )


def starting_picture(scene: Scene, number: int | None) -> ProducedItem:
    """Use a finished starting picture from this scene whose saved inputs still match."""
    pictures = finished_starting_pictures(scene)
    picture = pictures.filter(pk=number).first() if number is not None else pictures.first()
    if picture is None:
        if number is not None:
            raise Refused("Name a finished starting picture from this scene.")
        raise Refused("Draw or fit a starting picture for this scene first.")
    if why := scene_pictures.mismatch(picture, scene):
        raise Refused(f"The starting picture is out of date: {why}. Draw or fit a new one.")
    return picture


def open_run(scene: Scene) -> SceneAgentRun | None:
    """The unfinished run of scene work that the Producer itself started."""
    return _runs(scene).filter(finished_at__isnull=True).first()


def _runs(scene: Scene) -> QuerySet[SceneAgentRun]:
    return (
        SceneAgentRun.objects.filter(
            agent_fix__step__scene=scene, agent_fix__step__kind__in=MAKING_STEPS
        )
        .select_related("agent_fix")
        .order_by("-created_at", "-pk")
    )


def run_inputs(scene: Scene) -> dict[str, Any]:
    return {
        **lifecycle._row(scene),
        **{field: getattr(scene, field) for field in (*PLAN_CHOICES, *PRODUCT_FRAME_CHOICES)},
        "ends_on_end_picture": scene.ends_on_end_picture,
    }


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


def _tries_left(run: SceneAgentRun | None) -> int:
    return max(0, lifecycle.DIRECT_CLIP_TRIES - run.clips) if run is not None else 0


def review_tries_left(scene: Scene) -> int:
    run = _runs(scene).first()
    if run is None and scene.status == Scene.Status.PLANNED:
        return lifecycle.DIRECT_CLIP_TRIES
    return _tries_left(run)


def _carry_clip_tries(scene: Scene, run: SceneAgentRun) -> None:
    """A run the Producer opens itself carries on the scene's clip count, so ending a run
    never gives the scene four more tries. Only a run for the owner's change starts at 0."""
    earlier = _runs(scene).exclude(pk=run.pk).first()
    if earlier is not None and earlier.clips > run.clips:
        run.clips = earlier.clips
        run.save(update_fields=["clips"])


def run_for_making(
    call: ToolCall, scene: Scene, *, filming: bool = False, owner_asked: bool = False
) -> tuple[SceneAgentRun | None, AskedChangeFiling | None]:
    """Follow an owner's filing or continue the existing run during the first review."""
    from .producer_versions import awaits_first_review

    reviewing = awaits_first_review(call.session, scene.job)
    current = _runs(scene).first() if reviewing else open_run(scene)
    run, filing = one_agent_changes.run_for_work(
        call, scene, current, filming=filming, owner_asked=owner_asked
    )
    if not reviewing or (filing is not None and run is None):
        if run is None and filing is None:
            # A new Producer run carries on the scene's count, so refuse before any work.
            latest = _runs(scene).first()
            if latest is not None and not _tries_left(latest):
                raise ClipTriesUsed()
        return run, filing
    if run is None:
        raise Refused(f"Scene {scene.number} has no filming run to continue at this review.")
    if not _tries_left(run):
        raise ClipTriesUsed()
    return run, filing


def start_making_step(
    call: ToolCall,
    scene: Scene,
    kind: SceneStep.Kind,
    *,
    run: SceneAgentRun | None,
    note: str,
    picture: ProducedItem | None = None,
    made_from: ProducedItem | None = None,
    enqueue: bool = True,
    filing: AskedChangeFiling | None = None,
    picture_tool: str | None = None,
) -> SceneStep:
    """Queue work while holding the ad lock. The run keeps its first step as its anchor."""
    require_idle_scene(scene)
    step = _start_step(
        call,
        scene,
        kind,
        busy=f"Scene {scene.number} already has work in progress.",
        note=note,
        made_from=made_from,
        picture=picture,
        enqueue=enqueue,
    )
    if run is None:
        run = scene_agent.current_run(scene_agent.started(step))
        if filing is not None:
            one_agent_changes.attach_filing(run, filing)
        else:
            _carry_clip_tries(scene, run)
    elif run.finished_at is not None:
        # The earlier choice stays saved while the Producer makes another try in this run.
        fixing = run.agent_fix
        fixing.finished_at = None
        fixing.gave_up = ""
        fixing.save(update_fields=["finished_at", "gave_up"])
        run.finished_at = None
        run.save(update_fields=["finished_at"])
    call.agent_fix = run.agent_fix
    call.scene_run = run
    call.save(update_fields=["agent_fix", "scene_run"])
    if picture_tool is not None and filing is None and run.asked_filing_id is None:
        _record_unfiled_redraw(call, scene, picture_tool)
    return step


def _record_unfiled_redraw(call: ToolCall, scene: Scene, tool: str) -> None:
    from .producer_versions import _last_shown_file

    ad = scene.job
    if _last_shown_file(call.session, ad) is not None:
        notices.post_notice(
            ad,
            notices.PICTURE_REDRAW_WITHOUT_FILING,
            f"Ad {ad.number} scene {scene.number}: {tool} requested a starting picture "
            "without filing.",
            Message.Level.INFO,
            scene=scene.number,
        )


class LibraryPick(BaseModel):
    library_item: int = Field(description="The number of a photo in the ad's library.")
    take: str = Field(description="What to take from this photo.")
    whole_shop_model: bool = Field(
        default=False,
        description="Keep the person, clothes, setting and product from an original shop photo "
        "for a drawn scene that uses the product without the ad's saved person.",
    )


class EarlierPicturePick(BaseModel):
    picture: int = Field(
        description="A saved picture number for any ad in this chat, from the answer that "
        "made it or from read_ad."
    )
    take: str = Field(description="What to take from this picture.")


class CastPick(BaseModel):
    person: CastName = Field(description="The cast member's name.")
    take: str = Field(description="What to take from the cast member's portrait.")


REAL_SIZE_BOX = (
    "The real size of the product, and of whatever holds or wraps it, in this picture. The "
    "picture model knows no sizes: it draws only what your words and the picked photos show, "
    "so a product beside a hand, a body or furniture often comes out too small, too big or "
    "with part of it missing. Give the product's whole real size, every measured part and not "
    "only the part this shot is about, from the Product card and the option this ad shows; "
    "when the page gives no size, estimate it from the photos and say it is an estimate. Say "
    "that size against what is beside the product in this picture, in plain comparison words "
    "as well as the number (for example, a bag about as wide as the person's shoulders). Say "
    "where the whole product is in this frame: which parts show, and what hangs, trails, lies "
    "behind something or runs out of view. A gift box, bag, wrapping or case that holds the "
    "product gets no size from the model either, so it often comes out too small or too big "
    "for the product inside, also when the product is hidden inside it. It has to fit the "
    "product, so give its size worked out from the product's real size (the product's size "
    "plus what the container adds, and say it is worked out; when the Product card already "
    "gives a packed or boxed size, that is the container's size), and say it against the person "
    "holding or receiving it (hands, forearm, lap, shoulders), or against what is beside it "
    "when no one holds it. Say that the product is not in this picture only when neither the "
    "product nor anything holding it is in this picture. Code gives these words to the picture "
    "model with your description."
)
REAL_SIZE_BLANK = (
    "real_size is empty. It holds the product's whole real size in this picture, and the size "
    "of whatever holds or wraps the product, compared with what is beside it, and where the "
    "whole product is in the frame (or that neither the product nor anything holding it is in "
    "this picture)."
)
REAL_SIZE_LINE = "Real size in this picture: {size}"

NONE_IN_VIEW = "none in view"
PRODUCT_WORDS_BOX = (
    "The words printed on the product in this shot. The picture model draws the words it is "
    "given and leaves the rest blank or makes up its own, so copy them from the shop photo "
    "exactly as written. Give one entry per item in view, each with the item and its printed "
    "words. Long fine print can be named by its photo (for example, the ingredients panel as in "
    "library photo 3). The product is drawn as the shop's photos show it, so list every printed "
    f'word in view; never leave words off to make the picture easier. Answer "{NONE_IN_VIEW}" '
    "when this shot shows no words on the product. Code gives these words to the picture model "
    "with your description."
)
PRODUCT_WORDS_BLANK = (
    "product_words is empty. It holds the words printed on the product in this shot, copied "
    "from the shop photo: one entry per item in view, each with item and words filled, or "
    f'"{NONE_IN_VIEW}" when this shot shows no words on the product.'
)
PRODUCT_WORDS_LINE = "Words printed on the product, to draw exactly as written:"
PRODUCT_WORDS_REMINDER = (
    "The words you listed as printed on the product:\n{words}\nCompare them with the picture "
    "before filming. When they differ, fix the picture first: an edit_scene_picture that names "
    "the exact words, or the real shop photo fitted with use_shop_photo. "
)


class ProductWords(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: str = Field(description="Which item in the picture.")
    words: str = Field(
        description="Its printed words in view in this shot, copied as written from the shop photo."
    )


MUST_BE_SEEN_LINE = (
    "Must be in view for the story, large and in the foreground, never small at the back:"
)
MUST_BE_SEEN_REMINDER = "Look for each of these before filming: {seen}. "


def must_be_seen(box: Any) -> str:
    """The story's must-be-seen list for a picture, or nothing for a blank box or 'none'."""
    if not isinstance(box, str):
        return ""
    # The box itself writes 'none' in quotation marks, so a call may copy them.
    if box.casefold().strip(" \t\n.\"'\u201c\u201d\u2018\u2019") in ("", "none"):
        return ""
    return box.strip().rstrip(".")


def listed_words(product_words: Any) -> str:
    """The listed words, one item a line, or nothing for "none in view" or an unlisted box."""
    if not isinstance(product_words, list):
        return ""
    return "\n".join(
        f"- {entry['item'].strip()}: \u201c{entry['words'].strip()}\u201d"
        for entry in product_words
        if isinstance(entry, dict)
    )


def drawn_words(picture: ProducedItem) -> str:
    """The product words listed when this picture was first drawn, one item a line: back
    through a reuse in another scene and through an edit to the draw that made it. Nothing
    for a fitted shop photo, "none in view" or a draw saved before the box existed."""
    seen: set[int] = set()
    current: ProducedItem | None = picture
    while current is not None and current.pk not in seen:
        seen.add(current.pk)
        if (reused := (current.sent or {}).get("reused_from")) is not None:
            current = ProducedItem.objects.filter(pk=reused).first()
            continue
        step = current.step
        if step is None:
            return ""
        if step.tool_call.tool == "edit_scene_picture":
            current = step.picture
            continue
        if step.tool_call.tool in (DRAW_PURPOSE, PRODUCT_SHOT_TOOL):
            return listed_words(step.tool_call.arguments.get("product_words"))
        return ""
    return ""


# Spec #1640 part 10.1, word for word.
MATCH_FACT = (
    "Shots stay matched to each other in people, clothes, room and light whichever way they "
    "are made: a drawn shot takes another shot's picture as an earlier-picture pick, and a "
    "shot holding the shop's real product (use_shop_photo with real_product_in_scene) takes "
    "up to two other scenes in match_scenes. So a shot whose plan names a shop photo can be "
    "made with the real product after the drawn shots and still match them."
)
# Spec #1640 part 10.3: the box on draw_scene_picture and on each shot and redo of
# draw_product_shots.
DRAWN_BECAUSE_BOX = (
    "Only when the scene's plan names a shop photo whose real product goes into this shot "
    "(photo_showing_shot): why this picture is drawn instead of made with use_shop_photo and "
    f"real_product_in_scene from that photo. {PHOTO_DETAIL_FACT}"
)


# Spec #1688 part 18: why a picture is drawn in one step. Only a blank is refused; what is
# written is read by no code (Julian, Dec 14 2026: told, not forced).
ONE_STEP_BOX = (
    "Why this picture is drawn in one step here and not with draw_product_shots, which draws "
    'the product from one real photo. Write "no product" when this picture does not show '
    "the product. Any reason is taken as written."
)
ONE_STEP_BLANK = (
    "one_step_because is empty. Write why this picture is drawn in one step and not with "
    'draw_product_shots, or "no product" when it does not show the product.'
)


# Sent before Dec 22 2026, while code kept a keepable plan photo and drew the scene around it.
OLD_AROUND_TOOL_FACT = (
    "When a scene's plan names in photo_this_way a shop photo that shows the whole product, "
    "code keeps that picture and draws the scene around it. To draw the shot new instead, "
    "change the scene's plan first (edit_scene)."
)
AROUND_TOOL_FACT = (
    "This tool always draws a new picture; the photo the scene's plan names in "
    "photo_this_way goes in as a reference. To keep a real picture itself and have the scene "
    "drawn around it, use use_shop_photo with that library_item and method draw_around."
)
KEPT_AROUND = (
    "Scene {scene}: code kept real picture {photo} (your photo_this_way) and drew the scene "
    "around it."
)
FREE_DRAWING_HINT = (
    "To draw this shot new instead, change the scene's photo_this_way in the plan first "
    "(edit_scene), then draw it."
)
NOT_LAID = (
    "Scene {scene}: real picture {photo} couldn't be kept and drawn around ({why}), so code drew "
    "the scene as before, starting from it."
)
NOT_LAID_WITHOUT_SOURCE = (
    "Scene {scene}: real picture {photo} couldn't be kept and drawn around ({why}), so code "
    "drew the scene with the other available references."
)
CUT_NOT_LAID = (
    "Scene {scene}: real picture {photo} {why}, so code did not draw around it: beside an edge "
    "where the product leaves the picture the picture model would have to make the product "
    "up. Code drew the scene as before, starting from it.{whole} To keep the real product, "
    "name a picture that shows the whole product in photo_this_way, or start the shot from "
    "picture {photo} as it is (use_shop_photo, library_item {photo}, method crop)."
)
# KEPT_AROUND to AROUND_IGNORED: said only by steps saved before Dec 22 2026, when code drew
# around a keepable plan photo on its own (`draw_around_by_default`).
AROUND_IGNORED = (
    "Code ignored {boxes} for scene {scene}: drawing around a real picture does not use them."
)
_CUT = "cut-off: "
_PLANNED_PHOTO = "planned_draw_around_photo"
# The plan's photo, sent first as the picture to start from (steps from Dec 22 2026).
_PLAN_REFERENCE = "plan_reference_photo"
_NOT_LAID = "draw_around_fallback"
_FALLBACK_PICK = "Start from this picture of the product and keep the moment it shows."
_FALLBACK_PICK_LIMIT = "Code left out a reference to make room for planned picture {photo}."


def planned_photo(scene: Scene) -> int | None:
    if real_pictures.shows_the_product(scene):
        return real_pictures.photo_number(scene.planned_product_photo)
    return None


def around_person(scene: Scene, named: Sequence[str]) -> str | None:
    """Use the first picked cast member with a portrait, then the scene's own cast."""
    members = {member.name for member in ad_cast.members(scene.job)}
    for name in (*named, *ad_cast.visible(scene)):
        if name in members and ad_cast.portrait(scene.job, name) is not None:
            return name
    return None


def _library_item(scene: Scene, number: int) -> LibraryEntry | None:
    return next(
        (item for item in library_items.originals(scene.job) if item.number == number), None
    )


def around_picture(
    scene: Scene,
    number: int | None,
    person: str | None,
    *,
    polish: bool = True,
    saved_only: bool = False,
    match_cast: bool = False,
) -> tuple[LibraryEntry | None, str]:
    """The planned photo the drawing can keep, or the reason it can't be laid."""
    if number is None or not real_pictures.shows_the_product(scene):
        return None, ""
    item = _library_item(scene, number)
    if why := real_pictures.not_kept_why(scene, item, polish=polish):
        return None, why
    assert item is not None
    mark = (
        product_edges.saved_mark(scene.job, item)
        if saved_only
        else product_edges.mark(scene.job, item)
    )
    if mark is not None and mark.cut_off:
        return None, _CUT + mark.why()
    if why := real_pictures.customer_face_why(scene, item, person):
        return None, why
    if match_cast and (why := real_pictures.shop_person_why(scene.job, item)):
        return None, why
    return item, ""


def fallback_photo(scene: Scene, number: int) -> LibraryEntry | None:
    """The planned photo can guide a drawing when it remains an allowed reference."""
    item = _library_item(scene, number)
    return (
        item if item is not None and not real_pictures.picture_reference_why(scene, item) else None
    )


def _record_not_laid(step: SceneStep, number: int, why: str) -> str:
    scene = step.scene
    if why.startswith(_CUT):
        line = CUT_NOT_LAID.format(
            scene=scene.number,
            photo=number,
            why=why.removeprefix(_CUT).removeprefix("it "),
            whole=real_pictures.whole_pictures(scene, exclude=number),
        )
        kind = notices.CUT_OFF_NOT_DRAWN_AROUND
    else:
        pattern = NOT_LAID if fallback_photo(scene, number) else NOT_LAID_WITHOUT_SOURCE
        line = pattern.format(scene=scene.number, photo=number, why=why)
        kind = notices.DRAWN_AROUND_NOT_LAID
    # The ordinary requests write their own checkpoint. Keep the fallback and its notice
    # together so recovery does not retry the earlier edit or record the fallback twice.
    with transaction.atomic():
        saved = (
            SceneStep.objects.select_for_update()
            .filter(pk=step.pk, status=SceneStep.Status.RUNNING, taken_at=step.taken_at)
            .first()
        )
        if saved is None:
            raise DrawRequestInterrupted
        step.pictures_sent = [*saved.pictures_sent, {_NOT_LAID: line}]
        step.prompt = ""
        step.save(update_fields=["pictures_sent", "prompt"])
        notices.post_notice(scene.job, kind, line, Message.Level.INFO, scene=scene.number)
    return line


def draw_around_by_default(
    step: SceneStep,
    number: int,
    around: str,
    named: Sequence[str],
    ignored: Sequence[str],
    *,
    match_cast: bool = False,
) -> ProducedItem | str:
    """Execute the planned fit, or return its saved fallback line for ordinary drawing."""
    from .scene_agent.silent import PhotoFit, PhotoFitRefused

    for source in step.pictures_sent:
        if line := source.get(_NOT_LAID):
            return str(line)
    scene = step.scene
    call = step.tool_call
    old = step.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).first()
    if old is not None:
        return old
    requests = call.model_calls.filter(purpose=draw_around.PURPOSE)
    filtered_why = "the picture model's filter refused it"
    if (
        step.prompt
        and refused_everywhere(requests).exists()
        and not requests.filter(
            outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="file"
        ).exists()
    ):
        return _record_not_laid(step, number, filtered_why)
    person = around_person(scene, named)
    polish = photo_polish.enabled(step)
    item, why = around_picture(scene, number, person, polish=polish, match_cast=match_cast)
    if item is None:
        return _record_not_laid(step, number, why) if why else ""
    if polish:
        checked = screened(scene, item)
        if checked is not item and (why := real_pictures.not_kept_why(scene, checked)):
            return _record_not_laid(step, number, why)
        item = checked
    window = call.scene_run
    assert window is not None
    changes = [KEPT_AROUND.format(scene=scene.number, photo=number), FREE_DRAWING_HINT]
    if ignored:
        changes.append(AROUND_IGNORED.format(boxes=", ".join(ignored), scene=scene.number))
    fit = PhotoFit(method="draw_around", around=around, person=person)
    try:
        return fit._drawn_around(call, window, item, step=step, default_changes=tuple(changes))
    except Refused as refusal:
        filtered = isinstance(refusal.__cause__, BlockedBySafetyFilter)
        if not (isinstance(refusal, PhotoFitRefused) or filtered):
            raise
        why = filtered_why if filtered else str(refusal)
    return _record_not_laid(step, number, why)


def refuse_unexplained_draw(scene: Scene, drawn_because: str) -> None:
    """A shot whose plan names the shop photo its real product comes from is drawn only with a
    reason, the plan's or the call's. Only blanks are refused; no reason is judged."""
    photo = scene.photo_showing_shot
    if photo.isdigit() and not scene.draw_reason.strip() and not drawn_because.strip():
        raise Refused(
            f"Scene {scene.number}'s plan puts the shop's real product in from library photo "
            f"{photo}. Make it with use_shop_photo, library_item {photo} and "
            "real_product_in_scene, or fill drawn_because with why this picture is drawn "
            "instead."
        )


class DrawScenePicture(AdTool):
    __doc__ = (
        "Draw a scene's starting picture in the background. The answer arrives with the "
        "picture and its check findings. Code adds the ad's product photos and labels the "
        "references. The picture model takes at most 16 references, counting the product "
        f"photos, portraits and place code adds. {WEARER_PICK_GUIDANCE} Give the picture in your "
        f"own words, including what's visible at the start. {LOOK_FACT} {SIDE_RULE} {OPEN_RULE} "
        f"{PACKAGING_FACT} {REAL_PRODUCT_FACT} A shot that sees the product's main part from "
        "the same side as a shop photo does (whole, nothing in front of it), people too, can "
        f"hold the real product: use_shop_photo with real_product_in_scene. {MATCH_FACT} "
        f"{BARE_FIRST_FACT} Use this tool for a picture that does not show the product. "
        f"{AROUND_TOOL_FACT}"
    )

    name = DRAW_PURPOSE
    form_version = 1
    scene: int
    real_size: str = Field(description=REAL_SIZE_BOX)
    product_words: Literal["none in view"] | list[ProductWords] = Field(
        description=PRODUCT_WORDS_BOX
    )
    description: str = Field(description="The picture in your own words.")
    picks: list[LibraryPick | EarlierPicturePick | CastPick] = Field(
        default_factory=list,
        description="Never pick a how-to photo (Kind how-to): the picture model copies its "
        "pose. Follow its steps in words. An owner part's picture, or one made from it, goes "
        "only to the scenes that hold that part. A picture made from a photo the owner "
        "excluded for this scene can't be used in it.",
    )
    drawn_because: str = Field(default="", description=DRAWN_BECAUSE_BOX)
    one_step_because: str = Field(default="", description=ONE_STEP_BOX)
    must_be_seen: str = Field(
        default="",
        description="The things the story needs in view in this picture, from the story's list "
        "for this shot. 'none' when the shot has none.",
    )

    _saved_before: frozenset[str] = PrivateAttr(default=frozenset())

    @model_validator(mode="wrap")
    @classmethod
    def _saved_without_the_boxes(
        cls, data: Any, handler: ModelWrapValidatorHandler[DrawScenePicture], info: ValidationInfo
    ) -> DrawScenePicture:
        """A call saved before a box existed lacks it. Run again after a restart, it still
        draws, with no line for that box; a new call is refused a blank box in `run`."""
        if not isinstance(data, dict):
            return handler(data)
        missing = frozenset(
            box for box in ("real_size", "product_words", "one_step_because") if box not in data
        )
        filled = dict(data)
        if "real_size" in missing:
            filled["real_size"] = ""
        words = filled.get("product_words")
        if words is None or (isinstance(words, str) and not words.strip()):
            filled["product_words"] = []
        tool = handler(filled)
        if (info.context or {}).get("restarted"):
            tool._saved_before = missing
        return tool

    def product_words_blank(self) -> bool:
        if isinstance(self.product_words, str):
            return False
        return not self.product_words or any(
            not entry.item.strip() or not entry.words.strip() for entry in self.product_words
        )

    def run(self, call: ToolCall) -> str:
        caution = ""
        with transaction.atomic():
            started = call.scene_steps.filter(kind=SceneStep.Kind.DRAW_SCENE_PICTURE).first()
            if started is None:
                if not self.real_size.strip() and "real_size" not in self._saved_before:
                    raise Refused(REAL_SIZE_BLANK)
                if self.product_words_blank() and "product_words" not in self._saved_before:
                    raise Refused(PRODUCT_WORDS_BLANK)
                if (
                    not self.one_step_because.strip()
                    and "one_step_because" not in self._saved_before
                ):
                    raise Refused(ONE_STEP_BLANK)
                locked = locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
                number = planned_photo(locked) if call.form_version >= self.form_version else None
                flags = product_flags.drawing_limit(locked)
                named = [pick.person for pick in self.picks if isinstance(pick, CastPick)]
                keepable, _ = around_picture(
                    locked,
                    number,
                    around_person(locked, named),
                    saved_only=flags >= product_flags.SECOND_FLAG,
                )
                if keepable is None:
                    # A drawing from the plan's keepable photo was never held to these two
                    # refusals (it used to be drawn around); it still isn't.
                    product_flags.refuse_another_drawing(call, locked, flags)
                    refuse_unexplained_draw(locked, self.drawn_because)
                one_agent_changes.refuse_until_look_checked(locked)
                require_idle_scene(locked)
                run, filing = run_for_making(call, locked)
                if run is not None and run.starting_pictures >= run.starting_picture_limit:
                    raise Refused(lifecycle.picture_tries_used_up(run, "starting"))
                _, earlier, changes = self.references(locked, fallback=number)
                prior_notes = reusable_media.failed_picture_notes(picture for picture, _ in earlier)
                caution = " ".join(filter(None, [*changes, prior_notes]))
                step = start_making_step(
                    call,
                    locked,
                    SceneStep.Kind.DRAW_SCENE_PICTURE,
                    run=run,
                    note=self.description,
                    filing=filing,
                    picture_tool=self.name,
                )
                if number is not None:
                    step.pictures_sent = [{_PLAN_REFERENCE: number}]
                    step.save(update_fields=["pictures_sent"])
            else:
                numbers = [
                    pick.picture for pick in self.picks if isinstance(pick, EarlierPicturePick)
                ]
                sources = reusable_media.pictures(call.session_id).in_bulk(numbers)
                caution = reusable_media.failed_picture_notes(
                    sources[number] for number in numbers if number in sources
                )
            started_text = (
                f"Started scene {self.scene}'s starting picture. You'll see it when it's ready."
            )
            call.result = f"{started_text} {caution}" if caution else started_text
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result

    def references(
        self,
        scene: Scene,
        *,
        check_limit: bool = True,
        fallback: int | None = None,
        include_product: bool = True,
        replacement: SelectedPhoto | None = None,
    ) -> tuple[list[Pick], tuple[tuple[ProducedItem, str], ...], list[str]]:
        changes: list[str] = []
        originals = {item.number: item for item in library_items.originals(scene.job)}
        replaced = (
            {
                number
                for number, item in originals.items()
                if library_items.is_original_shop_photo(item)
            }
            if replacement is not None
            else set()
        )
        if replacement is not None and replacement.library_number is not None:
            replaced.add(replacement.library_number)
        library_picks = [
            pick
            for pick in self.picks
            if isinstance(pick, LibraryPick) and pick.library_item not in replaced
        ]

        earlier_picks = [pick for pick in self.picks if isinstance(pick, EarlierPicturePick)]
        cast_picks = [pick for pick in self.picks if isinstance(pick, CastPick)]
        named = {pick.library_item for pick in library_picks}
        if missing := sorted(named - originals.keys()):
            raise Refused(library_items.outside_ad_library(scene.job, missing))
        if scene_references.excluded_among(scene, named):
            raise Refused("The owner excluded a picked photo. Choose another library photo.")
        hard_list.refuse_part_picture_elsewhere(scene, list(named))
        hard_list.refuse_how_to_photo(scene.job, list(named))
        cleared = {
            pick.library_item
            for pick in library_picks
            if pick.whole_shop_model
            and (
                not can_redraw_shop_model(scene)
                or not library_items.is_original_shop_photo(originals[pick.library_item])
                or originals[pick.library_item].alone == "yes"
            )
        }
        if cleared:
            numbers = ", ".join(map(str, sorted(cleared)))
            changes.append(
                f"Code cleared whole_shop_model for library photo {numbers}: only an original "
                "shop photo of a person, in a scene without the ad's saved person, can carry it."
            )

        session_id = scene.job.session_id
        if session_id is None:
            raise Refused("Draw the scene's starting picture in its ad's chat.")
        earlier = reusable_media.pictures(session_id)
        by_number = earlier.in_bulk({pick.picture for pick in earlier_picks})
        if missing := sorted({pick.picture for pick in earlier_picks} - by_number.keys()):
            raise Refused(
                f"No finished scene pictures {', '.join(map(str, missing))} in this chat. "
                "Use the picture number returned for a finished draw or given by read_ad."
            )
        reusable_media.check_ancestry(scene, (item.file for item in by_number.values()))
        if any(not pick.take.strip() for pick in self.picks):
            changes.append(f"Code used the take '{DEFAULT_TAKE}' for picks left without one.")

        planned = [
            number
            for number in dict.fromkeys(scene.job.product_photos)
            if number in originals and originals[number].kind != "how-to"
        ]
        excluded = set(scene_references.excluded_among(scene, planned))
        excluded.update(scene_references.excluded(scene))
        if can_redraw_shop_model(scene) and (run := open_run(scene)) is not None:
            excluded.update(refused_shop_models(run))
        picks = [
            Pick(
                item=pick.library_item,
                take=pick.take.strip() or DEFAULT_TAKE,
                whole_shop_model=pick.whole_shop_model and pick.library_item not in cleared,
            )
            for pick in library_picks
        ]
        for saved in scene_references.tier_2(scene):
            number = scene_references.original_number(scene.job, saved.number)
            if (
                number in originals
                and number not in named
                and number not in replaced
                and number not in excluded
                and originals[number].kind != "how-to"
            ):
                hard_list.refuse_part_picture_elsewhere(scene, [number])
                picks.append(Pick(item=number, take=f"Use this to show {saved.for_}."))
                named.add(number)
        if include_product and replacement is None:
            product = as_the_product.chosen(
                scene.job, planned, leave_out=excluded, colour=cut_and_send.planned_colour(scene)
            )
            changes.extend(product.changes)
            picks.extend(
                Pick(item=item.number, take=product.line(item), as_product=True)
                for item in product.photos
                if item.number not in named
            )
        part = owner_parts.part_picture(scene)
        if part is not None and part.number not in named and part.number not in excluded:
            picks.append(Pick(item=part.number, take="Match this picture of the product's part."))
        portraits = ad_cast.scene_portraits(scene)
        cast = {member.name: member for member in ad_cast.members(scene.job)}
        directions = {pick.person: pick.take.strip() or DEFAULT_TAKE for pick in cast_picks}
        if unknown := directions.keys() - cast.keys():
            names = ", ".join(sorted(unknown))
            raise Refused(f"No cast members named {names}. Choose names from the plan.")
        for name in directions.keys() - portraits.keys():
            if portrait := ad_cast.portrait(scene.job, name):
                portraits[name] = portrait
        required = set(ad_cast.visible(scene)) if scene.people is not None else set()
        wearing = {name for name in required & cast.keys() if cast[name].wears_product}
        if omitted := wearing - directions.keys():
            names = ", ".join(sorted(omitted))
            directions.update(dict.fromkeys(omitted, WEARER_TAKE))
            changes.append(
                f"Code picked {names} (wears the product) with the take '{WEARER_TAKE}'."
            )
        missing_people = (required | directions.keys()) - portraits.keys()
        if missing_people:
            names = ", ".join(sorted(missing_people))
            raise Refused(
                f"Use create_person before drawing this scene. Missing portraits: {names}."
            )
        carried = [
            (by_number[pick.picture], pick.take.strip() or DEFAULT_TAKE) for pick in earlier_picks
        ]
        for name, item in portraits.items():
            member = cast.get(name)
            identity = f" ({member.identity()})" if member is not None else ""
            label = f"Match the face and appearance of cast member {name}{identity}. {PERSON_ONLY} "
            carried.append((item, label + directions.get(name, "")))
        room = page_views.MOST_PICTURES - pending_part_slot(scene, part_missing=part is None)
        if fallback is not None and fallback_photo(scene, fallback):
            picked = next((pick for pick in picks if pick.item == fallback), None)
            if picked is not None:
                picks = [pick for pick in picks if pick.item != fallback]
            else:
                if len(picks) + len(carried) == room:
                    optional = next(
                        (
                            pick
                            for pick in reversed(picks)
                            if not pick.as_product and (part is None or pick.item != part.number)
                        ),
                        None,
                    )
                    if optional is not None:
                        picks.remove(optional)
                    elif earlier_picks:
                        del carried[len(earlier_picks) - 1]
                    else:
                        optional = next((pick for pick in reversed(picks) if pick.as_product), None)
                        if optional is not None:
                            picks.remove(optional)
                    if len(picks) + len(carried) < room:
                        changes.append(_FALLBACK_PICK_LIMIT.format(photo=fallback))
            # A product-only crop loses the moment the plan chose. Send this as a scene photo.
            picks.insert(
                0,
                Pick(
                    item=fallback,
                    take=_FALLBACK_PICK,
                    whole_shop_model=picked.whole_shop_model if picked else False,
                ),
            )
        over = len(picks) + len(carried) + int(replacement is not None) - room
        if check_limit and over > 0 and (pieces := joined_pages.pieces_of(scene.job.product)):
            # Every piece keeps one real photo before any piece sends a second.
            added = [pick for pick in reversed(picks) if pick.as_product]
            left = joined_pages.to_drop(
                pieces,
                {item.number for item in as_the_product.real_photos(scene.job)},
                [pick.item for pick in picks if not pick.as_product],
                [pick.item for pick in added],
                over,
            )
            picks = [pick for pick in picks if pick not in [added[at] for at in left]]
        if check_limit and len(picks) + len(carried) + int(replacement is not None) > room:
            raise Refused(
                f"The picture model takes at most {page_views.MOST_PICTURES} reference photos, "
                "including the product photos, cast portraits and place. Remove some of your picks."
            )
        return picks, tuple(carried), changes


def pending_part_slot(scene: Scene, *, part_missing: bool) -> int:
    return int(
        part_missing
        and scene.owner_part is not None
        and not execution_boundary.defer_owner_parts(scene.job)
    )


def draw(step: SceneStep) -> ProducedItem:
    call = step.tool_call
    arguments = dict(call.arguments)
    saved = arguments.pop(REPLACEMENT_PHOTO, None) if call.agent == PRODUCT_SHOT_AGENT else None
    tool = DrawScenePicture.model_validate(arguments)
    replacement = SelectedPhoto.model_validate(saved) if saved is not None else None
    number = next(
        (saved[_PLANNED_PHOTO] for saved in step.pictures_sent if _PLANNED_PHOTO in saved), None
    )
    not_laid = ""
    if isinstance(number, int):
        named = [pick.person for pick in tool.picks if isinstance(pick, CastPick)]
        ignored = ["real_size"] if tool.real_size.strip() else []
        if tool.product_words and tool.product_words != NONE_IN_VIEW:
            ignored.append("product_words")
        if any(not isinstance(pick, CastPick) for pick in tool.picks):
            ignored.append("picks other than the cast")
        result = draw_around_by_default(step, number, tool.description, named, ignored)
        if isinstance(result, ProducedItem):
            return result
        if not step.tool_call.model_calls.filter(purpose=DRAW_PURPOSE).exists():
            product_flags.refuse_another_drawing(
                step.tool_call, step.scene, product_flags.drawing_limit(step.scene)
            )
        not_laid = result
    drawings = step.tool_call.model_calls.filter(purpose=DRAW_PURPOSE)
    if (
        step.prompt
        and not drawings.filter(
            outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="file"
        ).exists()
        and not refused_everywhere(drawings).exists()
    ):
        raise DrawRequestInterrupted
    fallback = number if not_laid and isinstance(number, int) else None
    if fallback is None:
        fallback = next(
            (saved[_PLAN_REFERENCE] for saved in step.pictures_sent if _PLAN_REFERENCE in saved),
            None,
        )
    tool.references(step.scene, fallback=fallback, replacement=replacement)
    prepare_owner_part(step.scene)
    picks, earlier, changes = tool.references(
        step.scene, fallback=fallback, replacement=replacement
    )
    if not_laid:
        changes.append(not_laid)
    description = tool.description
    if tool.real_size.strip():
        description += "\n" + REAL_SIZE_LINE.format(size=tool.real_size.strip())
    if words := listed_words(tool.model_dump()["product_words"]):
        description += f"\n{PRODUCT_WORDS_LINE}\n{words}"
    if seen := must_be_seen(tool.must_be_seen):
        description += f"\n{MUST_BE_SEEN_LINE} {seen}"
    if setting := setting_line(step.scene):
        description += f"\n{setting}"
    if distance := distance_line(step.scene):
        description += f"\n{distance}"
    return draw_starting_picture(
        step.tool_call,
        ProsePicture(description=description),
        picks,
        step=step,
        earlier=earlier,
        code_changes=tuple(change for change in changes if change not in step.tool_call.result),
        replacement=replacement,
    )


def prepare_owner_part(scene: Scene) -> None:
    """Prepare the ad's shared owner part before using it in a scene."""
    if (
        scene.owner_part
        and not owner_parts.picture_is_current(scene)
        and not execution_boundary.defer_owner_parts(scene.job)
    ):
        try:
            owner_parts.draw_part_picture(scene, skip_how_to=True)
        except owner_parts.PartPictureFailed as failed:
            raise Refused(str(failed)) from failed


def finished(step: SceneStep, made: ProducedItem | None) -> str:
    assert made is not None
    # The chat shows the picture only when it is filmed (#1970); its card is told it is made.
    step_signals.say_made(step)
    size = str(step.tool_call.arguments.get("real_size") or "").strip()
    reminder = (
        f'The real size you gave for this picture: "{size}". Compare the sizes in the '
        "picture with it before filming. "
        if size
        else ""
    )
    if words := listed_words(step.tool_call.arguments.get("product_words")):
        reminder += PRODUCT_WORDS_REMINDER.format(words=words)
    if seen := must_be_seen(step.tool_call.arguments.get("must_be_seen")):
        reminder += MUST_BE_SEEN_REMINDER.format(seen=seen)
    reminder += plan_words.room_check(step.scene.job, step.scene.number)
    from .look_check import after_redrawn

    answer = (
        f"Scene {step.scene.number}'s starting picture is ready. {reminder}{result(made).text}"
        + after_redrawn(step, made)
    )
    return with_before_film_fact(step.scene, answer) + product_flags.told(made)


def with_before_film_fact(scene: Scene, answer: str) -> str:
    """Tell the Producer what applies to the new starting picture before it films."""
    if scene.kind == Scene.Kind.TEXT or scene.owner_video is not None:
        return answer
    shows_product = scene.product_motion != "not shown"
    if shows_product and (polished := polished_not_filmed(scene.job)):
        answer = f"{answer}\n\n{polished}"
    if one_agent_note.is_people_shot(scene):
        if makes_clothes_ad(scene.job):
            fact, people = _clothes_ad_film_words(scene)
            closing = fact if shows_product else people
        else:
            closing = PEOPLE_FILM_FACT if shows_product else PEOPLE_BEFORE_FILM
        return f"{answer}\n\n{closing}"
    return f"{answer}\n\n{BEFORE_FILM_FACT}" if shows_product else answer


def _clothes_ad_film_words(scene: Scene) -> tuple[str, str]:
    """What a clothes ad's shot of a person is told, with the product in it and without. Only one
    that ends on an end picture is told to stay in place."""
    if not makes_longer_shots(scene.job):
        return DEC29_CLOTHES_AD_PEOPLE_FILM_FACT, DEC29_CLOTHES_AD_PEOPLE_BEFORE_FILM
    if scene.ends_on_end_picture == "yes":
        return CLOTHES_AD_STAY_FILM_FACT, CLOTHES_AD_STAY_BEFORE_FILM
    if scene.ends_on_end_picture == "no":
        return CLOTHES_AD_PEOPLE_FILM_FACT, CLOTHES_AD_PEOPLE_BEFORE_FILM
    # Saved before the box existed: the note such a shot was already getting.
    return JAN1_CLOTHES_AD_PEOPLE_FILM_FACT, JAN1_CLOTHES_AD_PEOPLE_BEFORE_FILM


def polished_not_filmed(job: Job) -> str:
    """Describe each newest polished starting picture still waiting for a clip."""
    newest = (
        job.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE, scene__isnull=False)
        .exclude(file="")
        .annotate(
            has_clip=Exists(
                job.produced.filter(
                    scene_id=OuterRef("scene_id"),
                    kind=ProducedItem.Kind.CLIP,
                    created_at__gte=OuterRef("created_at"),
                )
            ),
        )
        .order_by("scene__number", "-created_at", "-pk")
        .distinct("scene__number")
        .select_related("scene")
    )
    lines = []
    for picture in newest:
        assert picture.scene is not None
        number = ((picture.sent or {}).get("form") or {}).get("polished_from")
        if number is not None and not picture.has_clip:
            lines.append(
                photo_polish.SCENE_POLISHED.format(scene=picture.scene.number, number=number)
            )
    return "\n".join(lines)


def pictures(_step: SceneStep, made: ProducedItem | None) -> Sequence[Image]:
    assert made is not None
    return result(made).pictures
