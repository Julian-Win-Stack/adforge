"""Draw each product shot at full size. A shot with a photo showing the product this way
starts from that photo and is drawn in one request. Otherwise the product is drawn bare and
whole first, and what touches, holds or lies on it is added in a second edit (ADR 0037).

Each shot is code's own call (`SHOT_TOOL`, agent `PRODUCT_SHOT_AGENT`) with a starting-picture
step of its scene, so it is checked, kept and given to the Producer as any drawn picture is; the
call itself never enters the Producer's conversation, which holds only its one draw_product_shots
call.

Without a wide picture, what the words leave open (the table, loose props, the light) would
drift from shot to shot, so every later shot of a call also sends the first shot's final picture
to match those only, waiting for it while it is drawn (spec #1688 part 16.7)."""

from time import monotonic, sleep
from typing import Any, Literal, Self

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationInfo, model_validator

from chat import picture_progress
from chat.models import Message
from gateway.gateway import EDIT_SIZE, edit_picture
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import (
    as_the_product,
    cut_and_send,
    draw_around,
    drawn_size,
    library_items,
    notices,
    owner_parts,
    picture_rules,
    product_card,
    product_guides,
    product_look,
    scene_references,
    side_check,
    step_lines,
)
from jobs.library import LibraryEntry
from jobs.models import ProducedItem, Scene, SceneStep
from jobs.picture_rules import PICTURE_FIX_FACTS
from jobs.scene_look import with_ad_look

from . import hard_list, one_agent_changes, one_agent_scenes
from .loop import Refused
from .models import PRODUCT_SHOT_AGENT, ToolCall
from .producer_common import AdTool, _a_planned_scene
from .scene_agent import lifecycle, page_views, part_fix, product_flags, product_redraw
from .scene_agent.draw_starting_picture import (
    DrawRequestInterrupted,
    current_picture,
    keep_picture,
    swapped,
)
from .scene_agent.photos import SelectedPhoto
from .scene_agent.picture_check import check
from .scene_prompts import PRODUCT_DESIGN_LINE

SHOT_PURPOSE = "draw_product_shot"
# The second call: what touches, holds or lies on the product added to its bare picture.
ADD_PURPOSE = "draw_product_shot_add"
SHOT_TOOL = one_agent_scenes.PRODUCT_SHOT_TOOL

SHOT_REFUSED = "The picture model's safety filter refused these photos or this picture."
ADD_REFUSED = (
    "The picture model's safety filter refused to add what scene {scene}'s on_product names. "
    "A redo adds the same on_product again. To add something else, draw the scene again in "
    "shots with a new on_product."
)
EITHER = "Give either shots (draw new product shots) or redo (shots to draw again), not both."
NAMED_TWICE = "Name each scene once."
BLANK_PEOPLE = (
    "people_place_light is empty. It holds the people, the place and the light, written once "
    "for all the shots."
)
NO_WIDE = (
    "No one earlier draw_product_shots call holds scenes {scenes}. Redo only scenes drawn "
    "together, or draw them again with shots."
)
ON_PRODUCT_BOX = (
    "What touches, holds or lies on the product in this shot: a hand holding it, food on it, "
    'wool on its pins, a lid on it; or "nothing". It is drawn in the same request as the shot, '
    "from the shot's one photo."
)
DESCRIPTION_BOX = (
    "This shot's own picture: framing, pose, which side of the product the camera sees, where "
    "the product is and how big it is in the frame. What touches, holds or lies on it goes in "
    "on_product. Not what the product looks like: that comes from the one photo."
)
BLANK_ON_PRODUCT = (
    "Scene {scene}'s on_product is empty. Write what touches, holds or lies on the product "
    "in this shot, or nothing."
)
BARE_LINE = (
    "The product is bare and whole in this picture: nothing lies on it, no hand touches or "
    "holds it, and every part of it is in clear view."
)
# Prototype fix 9 (Dec 19 2026): every drawn product shot is drawn from ONE shop photo.
ONE_PHOTO_FACT = (
    f"{picture_rules.ONE_PHOTO_FACT} Pick the photo that shows the product from the side the "
    "shot's camera sees and in the same state (worn, held, standing, lying), the one that shows "
    "the most of what the camera will see. When no photo shows that side, turning the camera or "
    "changing the action to a side a photo shows keeps the product right."
)
START_PHOTO_BOX = (
    f"The library number of the ONE shop photo this shot is drawn from. {ONE_PHOTO_FACT}"
)
REDO_PHOTO_BOX = (
    "Leave null to draw again from the shot's photo. A library number here replaces it. "
    f"{ONE_PHOTO_FACT}"
)
PHOTO_BLANK = (
    "Scene {scene}: photo_this_way is blank. Name the library number of the one shop photo this "
    "shot is drawn from. Nothing was drawn."
)
PHOTO_UNUSABLE = (
    "Scene {scene}: library photo {photo} can't start this shot. {why} Name another shop photo "
    "in photo_this_way. Nothing was drawn."
)
# The draw words tested by hand (fix-9 test T1, START-FROM-PHOTO), cut to the app's lines.
ONE_PHOTO_LINE = "Image 1: the shop's real photo of the product."
ONE_PHOTO_COLOUR_LINE = (
    "The same product in the ad's colour, {colour}. Take only its colour from this photo."
)
ONE_PHOTO_PRODUCT = (
    "The product is exactly the one in image 1, seen from the same side: every part, mark, zip, "
    "strip and piece of lettering keeps its shape, its size and its place on the product. Draw "
    "no part of the product that image 1 does not show. Add no logo, text or part."
)
ONE_PHOTO_COLOUR = "Draw the product in {colour}."
ONE_PHOTO_SCENE = (
    "Take the person, the place and the light from this shot's words and the other images. Do "
    "not copy image 1's background or person."
)
ONE_PHOTO_END = "One complete, sharp vertical photo. No text added."
SAME_PICTURE_REASON_HELP = (
    "Only when you draw for an owner's change starting from the same photo this scene's "
    "picture was already drawn from: why will the same picture give a different result? "
    "Any reason is taken as written. Blank otherwise."
)
SAME_PICTURE_REASON_BLANK = (
    f"Scene {{scene}} was already drawn starting from library photo {{photo}}. {PICTURE_FIX_FACTS} "
    "To draw from the same photo anyway, fill same_picture_reason: why will the same picture "
    "give a different result? Nothing was drawn and no try was used."
)
SAME_PICTURE_REASON_FORM_VERSION = 1
DRAW_AROUND_FORM_VERSION = 2
START_PHOTO_LINE = (
    "Image 1: the shop's own photo of this product being used. This is the moment to draw: "
    "start from this photo. Keep how the product is used in it: the hand or body pose, where "
    "the product sits against the hand, body or thing, which way round it is, how big it is "
    "against them, and which part of it is hidden. Repaint the person, clothes, room and light "
    "as this shot says, and the product's colour as the product photos show it."
)
START_PHOTO_MOMENT = (
    "Take from image 1 only the moment: the pose and the product's place and size against the "
    "person or thing. Do not copy its printed words, background, colour or light unless this "
    "shot asks for them."
)
ON_PRODUCT_LINE = "What touches, holds or lies on the product: {on_product}"
STARTED_FROM_PHOTO = "Drawn starting from library photo {number}."
START_PHOTO_LEFT_OUT = (
    "Code ignored library photo {photo} for scene {scene}'s photo_this_way. {why}"
)
START_PHOTO_UNAVAILABLE = "It is not among the ad's original library items."
START_PHOTO_EXCLUDED = "The owner excluded this photo for the scene."
REFERENCE_LIMIT = (
    "The picture model takes at most {most} reference photos, including the product photos, "
    "cast portraits and place."
)
START_PHOTO_REDO_CHANGE = "Change: {change}"
REDO_CHANGE_LINE = (
    "Change: {change} Anything that touches or lies on the product is added in a later step, "
    "not here."
)
ADD_KEEP_LINE = (
    "Edit image 1. Keep the product exactly as drawn in image 1: the same size, place, angle, "
    "outline, proportions and every detail, redrawn nowhere except where the new things "
    "cover it. Keep the people, clothes, place, light and framing of image 1. Keep printed "
    "or engraved words on the product in view unless the added thing must cover them."
)
ADD_PHOTO_LINE = (
    "Image {number}: The ad's product, a real photo of it. The product in image 1 already "
    "matches it; keep it so."
)
# The most real product photos sent to the add call, after the bare picture.
ADD_PHOTOS = 2
# What on_product says when nothing touches the product, read stripped, lower-cased and
# without one trailing full stop: no second call is made.
NOTHING_ON = frozenset({"", "nothing", "none", "no", "n/a", "nothing touches it", "nothing on it"})
# Stripped from both ends of on_product before it is read as "nothing": spaces and quotation
# marks, straight and curly.
ENDS = " \t\n\"'\u201c\u201d\u2018\u2019"
# Saved between call 1's request and call 2's in the picture's saved request.
THEN_EDITED = "--- then, as an edit of that picture ---"
# Sent last to a later shot's first call: the call's first shot's final picture (part 16.7).
MATCH_LINE = (
    "Image {number}: an earlier shot of this same ad. Match its table, background props, "
    "cloth, loose things and light only. The product comes from the shop's real photos and "
    "the written look, not from this picture."
)
# A later shot looks for the first shot's final picture every MATCH_LOOK_SECONDS, at most
# MATCH_WAIT_SECONDS, then draws without it. All shots start together; the worker runs many
# steps at once, so a waiting shot does not hold the first one back.
MATCH_ONE_PHOTO_LINE = (
    "Image {number}: an earlier shot of this same ad. Match its table, background props, "
    "cloth, loose things and light only. The product comes from image 1 alone, not from this "
    "picture."
)
MATCH_LOOK_SECONDS = 3
MATCH_WAIT_SECONDS = 420
PIECE_PHOTO_LINE = "{line} It is the piece in library photo {number}."
PIECE_LINE = " This {what} shows the piece in library photo {number}."

TOLD = (
    "Draw an ad's product shots, the shots whose starting picture shows the product, in one "
    "call. Code draws each shot alone at full size from ONE real shop photo, named in "
    "photo_this_way, plus the cast pictures and your words; no other product photo is sent. "
    f"{ONE_PHOTO_FACT} "
    "When the plan's photo can be kept as it is, code draws the scene around it instead. "
    "People, clothes, room and light stay matched from shot to shot through "
    "people_place_light, written once for all the shots, and the cast pictures. Each "
    "full-size picture is checked against its one photo and arrives like a drawn picture, "
    "ready to film. Shots in different places can be listed together, each with its place in "
    "its own description. A shot that does not show the product is drawn with "
    "draw_scene_picture. A bad shot is redone alone with redo in place of shots: code draws "
    "only that shot again, with your change; the other shots stay as they are. "
    f"{one_agent_scenes.MATCH_FACT} {one_agent_scenes.LOOK_FACT} "
    f"{one_agent_scenes.AROUND_TOOL_FACT}"
)
STARTED = (
    "Started scenes {scenes}. Each starting picture is drawn alone at full size from the real "
    "photos with the product bare, then what touches it is added, checked, and arrives on its "
    "own."
)
STARTED_WITH_START_PHOTOS = (
    "Started scenes {scenes}. Each starting picture is drawn at full size, checked, and "
    "arrives on its own."
)


class Shot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    description: str = Field(description=DESCRIPTION_BOX)
    # Defaults to blank so a call without it is refused with BLANK_ON_PRODUCT, not a schema error.
    on_product: str = Field(default="", description=ON_PRODUCT_BOX)
    real_size: str = Field(description=one_agent_scenes.REAL_SIZE_BOX)
    product_words: Literal["none in view"] | list[one_agent_scenes.ProductWords] = Field(
        description=one_agent_scenes.PRODUCT_WORDS_BOX
    )
    product_photo: int | None = Field(
        default=None,
        description="Only for a set of different-looking pieces: the library number of the "
        "real photo of the piece this shot shows.",
    )
    # Required in the schema; a blank (null) is refused with PHOTO_BLANK, never judged.
    photo_this_way: int | None = Field(description=START_PHOTO_BOX)
    same_picture_reason: str = Field(default="", description=SAME_PICTURE_REASON_HELP)
    drawn_because: str = Field(default="", description=one_agent_scenes.DRAWN_BECAUSE_BOX)


class Redo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    change: str = Field(description="What to change in this shot.")
    photo_this_way: int | None = Field(default=None, description=REDO_PHOTO_BOX)
    same_picture_reason: str = Field(default="", description=SAME_PICTURE_REASON_HELP)
    drawn_because: str = Field(default="", description=one_agent_scenes.DRAWN_BECAUSE_BOX)


class DrawProductShots(AdTool):
    __doc__ = TOLD

    name = "draw_product_shots"
    form_version = DRAW_AROUND_FORM_VERSION
    people_place_light: str = Field(
        default="",
        description="The people, the place and the light, written once for all the shots. "
        "A redo keeps the earlier one.",
    )
    picks: list[one_agent_scenes.CastPick] = Field(
        default_factory=list,
        description="The cast members in these shots, once. "
        + one_agent_scenes.WEARER_PICK_GUIDANCE,
    )
    shots: list[Shot] = Field(
        default_factory=list,
        description="The ad's product shots, in the ad's order. Leave empty for a redo.",
    )
    redo: list[Redo] = Field(
        default_factory=list,
        description="Shots drawn earlier with this tool to draw again, each with what to "
        "change. Leave shots empty.",
    )

    _restarted: bool = PrivateAttr(default=False)

    @model_validator(mode="after")
    def _remember_restart(self, info: ValidationInfo) -> Self:
        self._restarted = bool((info.context or {}).get("restarted"))
        return self

    def run(self, call: ToolCall) -> str:
        if bool(self.shots) == bool(self.redo):
            raise Refused(EITHER)
        named = self.shots or self.redo
        scenes = [each.scene for each in named]
        if len(set(scenes)) != len(scenes):
            raise Refused(NAMED_TWICE)
        if (
            settings.SIDE_CHECK_BEFORE_DRAW
            and not ToolCall.objects.filter(
                session=call.session, call_id__startswith=f"{call.call_id}~"
            ).exists()
        ):
            # Fix 9 item 6: out of the ad's lock, before anything is drawn or charged.
            self._refuse_unseen_sides(call)
        changes: list[str] = []
        with transaction.atomic():
            # Run again after a restart, the shots this call already started stand as they are.
            if ToolCall.objects.filter(
                session=call.session, call_id__startswith=f"{call.call_id}~"
            ).exists():
                return call.result
            locked_scenes: dict[int, Scene] = {}
            for each in named:
                locked = one_agent_scenes.locked_scene(
                    call, each.scene, ad=self.ad, needs_clip=False
                )
                one_agent_changes.refuse_until_look_checked(locked)
                locked_scenes[each.scene] = locked
            if self.shots:
                groups = self._groups(call, changes)
            else:
                groups = self._redone(call)
            originals = {
                photo.number: photo
                for photo in library_items.originals(locked_scenes[scenes[0]].job)
            }
            start_photos: dict[int, int] = {}
            around_photos: dict[int, int] = {}
            draw_around_plan = not self._restarted or call.form_version >= DRAW_AROUND_FORM_VERSION
            cast_names = {
                entry["scene"]: [pick["person"] for pick in group["cast"]]
                for group, wanted in groups
                for entry in group["shots"]
                if entry["scene"] in wanted
            }
            for each in named:
                locked = locked_scenes[each.scene]
                override = each.photo_this_way
                planned = one_agent_scenes.planned_photo(locked) if draw_around_plan else None
                person = one_agent_scenes.around_person(locked, cast_names.get(each.scene, []))
                keep, _ = one_agent_scenes.around_picture(locked, planned, person)
                planned_item = originals.get(planned) if planned is not None else None
                real_source = planned_item is not None and library_items.is_original_shop_photo(
                    planned_item.model_copy(update={"words": None})
                )
                if keep is None:
                    product_flags.refuse_another_drawing(call, locked, self.name)
                if planned is not None and real_source:
                    around_photos[each.scene] = planned
                    if keep is None:
                        one_agent_scenes.refuse_unexplained_draw(locked, each.drawn_because)
                    if keep is not None and override is not None and override != planned:
                        changes.append(
                            one_agent_scenes.PLAN_KEPT.format(scene=each.scene, photo=planned)
                        )
                else:
                    one_agent_scenes.refuse_unexplained_draw(locked, each.drawn_because)
                    if planned is not None:
                        around_photos[each.scene] = planned
                # Fix 9: the ONE shop photo this shot is drawn from (also when drawing around
                # the plan's photo can't lay it): the call's box, else the plan's, else the
                # scene's saved one. None is refused; the bare-first way is not reached.
                saved = int(locked.photo_this_way) if locked.photo_this_way.isdecimal() else None
                fallback = planned if planned is not None and real_source else saved
                number = override if override is not None else fallback
                if number is None:
                    raise Refused(PHOTO_BLANK.format(scene=each.scene))
                why = _start_photo_problem(locked, number, originals.get(number))
                if why and number == override and fallback is not None and fallback != override:
                    # A slip in the box is harmless: the plan's photo is used, and said so.
                    changes.append(_record_left_out(locked, override, why))
                    number = fallback
                    why = _start_photo_problem(locked, number, originals.get(number))
                if why:
                    raise Refused(PHOTO_UNUSABLE.format(scene=each.scene, photo=number, why=why))
                if number != saved and keep is None:
                    locked.photo_this_way = str(number)
                    locked.save(update_fields=["photo_this_way"])
                start_photos[each.scene] = number
            # Older saved calls can replay with the reason box absent. A checkpoint
            # from a form that offered the box still requires a reason on reuse.
            older_form = self._restarted and call.form_version < SAME_PICTURE_REASON_FORM_VERSION
            for each in named:
                start_photo = start_photos.get(each.scene)
                if (
                    start_photo is not None
                    and not each.same_picture_reason.strip()
                    and not (older_form and "same_picture_reason" not in each.model_fields_set)
                ):
                    _refuse_reused_photo(call, locked_scenes[each.scene], start_photo)
            for group, wanted in groups:
                for index, each in enumerate(group["shots"]):
                    if each["scene"] in wanted:
                        number = each["scene"]
                        _start_shot(
                            call,
                            self.ad,
                            group,
                            index,
                            wanted[number],
                            photo_this_way=start_photos.get(number),
                            around_photo=around_photos.get(number),
                        )
            started = ", ".join(map(str, scenes))
            line = STARTED_WITH_START_PHOTOS
            call.result = " ".join([line.format(scenes=started), *changes])
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result

    def _refuse_unseen_sides(self, call: ToolCall) -> None:
        """Refuse the call, free, when a shot to be drawn films a side of the product its one
        photo does not show at all; the answer names what each photo shows and the shop's
        photos by side."""
        earlier: dict[int, str] = {}
        if self.redo:
            group = next(
                (
                    arguments["wide"]
                    for arguments in ToolCall.objects.filter(session=call.session, tool=SHOT_TOOL)
                    .order_by("-created_at", "-pk")
                    .values_list("arguments", flat=True)
                    if {each.scene for each in self.redo}
                    <= {shot["scene"] for shot in arguments["wide"]["shots"]}
                ),
                None,
            )
            if group is None:
                return
            earlier = {shot["scene"]: str(shot["description"]) for shot in group["shots"]}
        lines: list[str] = []
        job = None
        for each in self.shots or self.redo:
            try:
                scene = _a_planned_scene(call, each.scene, ad=self.ad)
            except Refused:
                return
            job = scene.job
            originals = {item.number: item for item in library_items.originals(job)}
            planned = one_agent_scenes.planned_photo(scene)
            if planned is not None:
                person = one_agent_scenes.around_person(scene, [])
                keep, _ = one_agent_scenes.around_picture(scene, planned, person)
                if keep is not None:
                    # Kept around the real photo: the shot is that photo's own view.
                    continue
            saved = int(scene.photo_this_way) if scene.photo_this_way.isdecimal() else None
            number = each.photo_this_way
            if number is None:
                number = planned if planned in originals else saved
            item = originals.get(number) if number is not None else None
            if item is None:
                continue
            if isinstance(each, Shot):
                words = each.description
            else:
                words = " ".join(
                    part for part in (earlier.get(each.scene, ""), each.change) if part
                )
            side = side_check.ask(
                job,
                item.file,
                product_card.card_of(job).name,
                " ".join(words.split()),
                scene=each.scene,
            )
            if side.unseen:
                lines.append(side_check.refusal(job, each.scene, item.number, side))
        if lines and job is not None:
            raise Refused(
                " ".join([*lines, side_check.WAYS.format(sides=side_check.sides_line(job))])
            )

    def _groups(
        self, call: ToolCall, changes: list[str]
    ) -> list[tuple[dict[str, Any], dict[int, str]]]:
        if not self.people_place_light.strip():
            raise Refused(BLANK_PEOPLE)
        for each in self.shots:
            if not each.description.strip():
                raise Refused(f"Scene {each.scene}'s description is empty.")
            if not each.real_size.strip():
                raise Refused(f"Scene {each.scene}: {one_agent_scenes.REAL_SIZE_BLANK}")
            if not each.on_product.strip():
                raise Refused(BLANK_ON_PRODUCT.format(scene=each.scene))
        job = one_agent_scenes.locked_scene(
            call, self.shots[0].scene, ad=self.ad, needs_clip=False
        ).job
        real = {item.number for item in as_the_product.real_photos(job)}
        shots = []
        for each in self.shots:
            dumped = each.model_dump(
                exclude_none=True, exclude={"photo_this_way", "same_picture_reason"}
            )
            if each.product_photo is not None and each.product_photo not in real:
                dumped.pop("product_photo")
                changes.append(
                    f"Code left out library photo {each.product_photo} as scene {each.scene}'s "
                    "piece: it is not a real photo of the product."
                )
            shots.append(dumped)
        # All the shots of one call are one group, however many there are.
        group: dict[str, Any] = {
            "group": str(call.pk),
            "people_place_light": self.people_place_light.strip(),
            "cast": [pick.model_dump() for pick in self.picks],
            "shots": shots,
        }
        return [(group, {each["scene"]: "" for each in shots})]

    def _redone(self, call: ToolCall) -> list[tuple[dict[str, Any], dict[int, str]]]:
        wanted = {each.scene: each.change.strip() for each in self.redo}
        for scene, change in wanted.items():
            if not change:
                raise Refused(f"Scene {scene}'s change is empty. Say what to change in the shot.")
        job = one_agent_scenes.locked_scene(
            call, self.redo[0].scene, ad=self.ad, needs_clip=False
        ).job
        named = ", ".join(map(str, wanted))
        earlier = (
            ToolCall.objects.filter(session=call.session, job=job, tool=SHOT_TOOL)
            .order_by("-created_at", "-pk")
            .values_list("arguments", flat=True)
        )
        group = next(
            (
                arguments["wide"]
                for arguments in earlier
                if wanted.keys() <= {each["scene"] for each in arguments["wide"]["shots"]}
            ),
            None,
        )
        if group is None:
            raise Refused(NO_WIDE.format(scenes=named))
        return [(group, wanted)]


def _refuse_reused_photo(call: ToolCall, scene: Scene, photo: int) -> None:
    newest = (
        one_agent_scenes.finished_starting_pictures(scene)
        .values_list("sent__form", flat=True)
        .first()
    ) or {}
    newest_source = (
        newest.get("real_photo") if newest.get("by_default") else newest.get("start_from")
    )
    if newest_source != photo:
        return
    one_agent_scenes.require_idle_scene(scene)
    run, filing = one_agent_scenes.run_for_making(call, scene)
    if one_agent_changes.is_owner_change(call, scene, run, filing):
        raise Refused(SAME_PICTURE_REASON_BLANK.format(scene=scene.number, photo=photo))


class ShotPicture(one_agent_scenes.DrawScenePicture):
    """Code's own call for one shot of a draw_product_shots; the Producer never calls it."""

    name = SHOT_TOOL
    product_photo: int | None = None
    # The effective number at the time the parent call started this shot.
    photo_this_way: int | None = None
    around_photo: int | None = None
    # The shot's group: its name, every shot of it with its on_product, the people, place and
    # light and the cast picks. Named `wide` because saved calls carry that name.
    wide: dict[str, Any]
    index: int
    change: str = ""

    def run(self, call: ToolCall, *, picture_tool: str | None = None) -> str:
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            call.job = scene.job
            call.save(update_fields=["job"])
            one_agent_scenes.require_idle_scene(scene)
            run, filing = one_agent_scenes.run_for_making(call, scene)
            if run is not None and run.starting_pictures >= run.starting_picture_limit:
                raise Refused(
                    f"Scene {scene.number}: {lifecycle.picture_tries_used_up(run, 'starting')}"
                )
            named = [
                pick.person for pick in self.picks if isinstance(pick, one_agent_scenes.CastPick)
            ]
            person = one_agent_scenes.around_person(scene, named)
            keep, _ = one_agent_scenes.around_picture(scene, self.around_photo, person)
            if keep is None:
                start, _ = _starting_photo(scene, self.photo_this_way)
                _reference_rows(scene, self, start)
            one_agent_scenes.start_making_step(
                call,
                scene,
                SceneStep.Kind.DRAW_SCENE_PICTURE,
                run=run,
                note=self.change or self.description,
                filing=filing,
                picture_tool=picture_tool,
            )
        return f"Started scene {scene.number}'s product shot."


def _start_shot(
    call: ToolCall,
    ad: int | None,
    group: dict[str, Any],
    index: int,
    change: str,
    *,
    photo_this_way: int | None = None,
    around_photo: int | None = None,
) -> None:
    each = group["shots"][index]
    arguments: dict[str, Any] = {
        "ad": ad,
        "scene": each["scene"],
        "real_size": each["real_size"],
        "product_words": each["product_words"],
        "description": each["description"],
        "picks": group["cast"],
        "wide": group,
        "index": index,
        **({"product_photo": each["product_photo"]} if each.get("product_photo") else {}),
        **({"photo_this_way": photo_this_way} if photo_this_way is not None else {}),
        **({"around_photo": around_photo} if around_photo is not None else {}),
        **({"change": change} if change else {}),
    }
    tool = ShotPicture.model_validate(arguments)
    child = ToolCall.objects.create(
        session=call.session,
        job=call.job,
        agent=PRODUCT_SHOT_AGENT,
        tool=SHOT_TOOL,
        call_id=f"{call.call_id}~{each['scene']}",
        arguments=arguments,
        read_up_to=call.read_up_to,
        started_at=timezone.now(),
        turn_stamp=call.turn_stamp,
    )
    child.result = tool.run(
        child,
        picture_tool=call.tool if call.tool == DrawProductShots.name else None,
    )
    child.answer = "made"
    child.finished_at = timezone.now()
    child.save(update_fields=["result", "answer", "finished_at"])


def adds_on_product(on_product: str) -> bool:
    """Whether a shot's on_product names something to add to its bare picture: not when it
    is one of NOTHING_ON, read without spaces and quotation marks at its ends, one trailing
    full stop and capitals (the box itself writes "nothing" in quotation marks)."""
    text = on_product.strip(ENDS)
    text = (text[:-1] if text.endswith(".") else text).strip(ENDS)
    return text.lower() not in NOTHING_ON


type PhotoRows = list[tuple[LibraryEntry, str]]


def _reference_rows(
    scene: Scene, tool: ShotPicture, start: SelectedPhoto | None
) -> tuple[PhotoRows, PhotoRows, tuple[tuple[ProducedItem, str], ...], list[str]]:
    """Choose and count the references before producing any picture variants."""
    picks, carried, changes = tool.references(scene, check_limit=start is None)
    originals = {item.number: item for item in as_the_product.real_photos(scene.job)}
    every = {item.number: item for item in library_items.originals(scene.job)}
    piece = tool.product_photo
    named = [piece] if piece is not None and piece in originals else []
    if start is not None:
        # Fix 9: drawn from ONE shop photo, so no other product photo goes as a hint; only a
        # photo of the ad's colour when the start photo shows another colour, as colour only.
        found = _colour_photo(scene, start)
        chosen = [] if found is None else [found]
        named = []
    else:
        chosen = [
            (originals[number], PIECE_PHOTO_LINE.format(line=as_the_product.LINE, number=number))
            for number in named
        ] + [
            (every[pick.item], pick.take)
            for pick in picks
            if pick.as_product and pick.item not in named
        ]
    others = [
        (every[pick.item], pick.take)
        for pick in picks
        if not pick.as_product and (start is None or every[pick.item].file != start.file)
    ]
    reserved = one_agent_scenes.pending_part_slot(
        scene, part_missing=owner_parts.part_picture(scene) is None
    )
    count = int(start is not None) + len(chosen) + len(others) + len(carried) + reserved
    if count > page_views.MOST_PICTURES:
        raise Refused(REFERENCE_LIMIT.format(most=page_views.MOST_PICTURES))
    return chosen, others, carried, [c for c in changes if c.startswith(as_the_product.CHANGES)]


def other_colour(scene: Scene, start: SelectedPhoto) -> str:
    """The ad's colour when the start photo shows the product in another one; else blank."""
    colour = cut_and_send.planned_colour(scene)
    if not colour:
        return ""
    item = next(
        (
            each
            for each in library_items.originals(scene.job)
            if each.number == start.library_number
        ),
        None,
    )
    if item is None or item.colour in (colour, "none"):
        return ""
    return colour


def _colour_photo(scene: Scene, start: SelectedPhoto) -> tuple[LibraryEntry, str] | None:
    """One real photo of the product in the ad's colour, labelled colour only, when the start
    photo shows another colour and such a photo exists."""
    colour = other_colour(scene, start)
    if not colour:
        return None
    for item in as_the_product.real_photos(scene.job):
        if item.colour == colour and item.number != start.library_number:
            return item, ONE_PHOTO_COLOUR_LINE.format(colour=colour)
    return None


def _record_left_out(scene: Scene, number: int, why: str) -> str:
    line = START_PHOTO_LEFT_OUT.format(scene=scene.number, photo=number, why=why)
    notices.post_notice(
        scene.job, notices.SHOT_START_PHOTO_LEFT_OUT, line, Message.Level.INFO, scene=scene.number
    )
    return line


def _start_photo_problem(scene: Scene, number: int, photo: LibraryEntry | None) -> str:
    """Keep the existing rules for what a scene can send to the picture model."""
    if photo is None:
        return START_PHOTO_UNAVAILABLE
    if scene_references.excluded_among(scene, [number]):
        return START_PHOTO_EXCLUDED
    try:
        hard_list.refuse_part_picture_elsewhere(scene, [number])
        hard_list.refuse_how_to_photo(scene.job, [number])
    except Refused as refusal:
        return str(refusal)
    return ""


def _starting_photo(scene: Scene, number: int | None) -> tuple[SelectedPhoto | None, str]:
    if number is None:
        return None, ""
    photo = next(
        (item for item in library_items.originals(scene.job) if item.number == number), None
    )
    if why := _start_photo_problem(scene, number, photo):
        return None, why
    assert photo is not None
    return SelectedPhoto(
        file=photo.file, line=ONE_PHOTO_LINE, library_number=number, original_file=photo.file
    ), ""


def _scene_photos(scene: Scene, others: PhotoRows, first: int) -> list[SelectedPhoto]:
    """The scene's other picks a drawing sends, as draw_scene_picture sends them: the owner's
    photos for this scene and the owner part's picture."""
    originals = library_items.originals(scene.job) if others else []
    return [
        SelectedPhoto(
            file=swapped(scene, originals, item).file,
            line=f"Image {first + number}: {take}",
            library_number=item.number,
            original_file=item.file,
        )
        for number, (item, take) in enumerate(others)
    ]


def _cast(carried: tuple[tuple[ProducedItem, str], ...], first: int) -> list[SelectedPhoto]:
    return [
        SelectedPhoto(file=item.file, line=f"Image {first + number}: {take}", scene_picture=item.pk)
        for number, (item, take) in enumerate(carried)
    ]


def _shot_lines(each: dict[str, Any]) -> list[str]:
    words = one_agent_scenes.listed_words(each.get("product_words"))
    piece = (
        PIECE_LINE.format(what="shot", number=each["product_photo"])
        if each.get("product_photo")
        else ""
    )
    return [
        f"{each['description'].strip()}{piece}",
        f"Real size in this shot: {each['real_size'].strip()}",
        f"{one_agent_scenes.PRODUCT_WORDS_LINE}\n{words}" if words else "",
    ]


def draw_shot(step: SceneStep) -> ProducedItem:
    """Draw a shot from the planned moment or from the bare product, then check and keep it."""
    old = step.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).first()
    if old is not None:
        return old
    call = step.tool_call
    window = call.scene_run
    assert window is not None
    scene = step.scene
    if window.starting_pictures >= window.starting_picture_limit:
        raise Refused(lifecycle.picture_tries_used_up(window, "starting"))
    tool = ShotPicture.model_validate(call.arguments)
    group = tool.wide
    each = group["shots"][tool.index]
    # A shot saved before the box existed has none: read as empty, so no second call.
    on_product = str(each.get("on_product") or "").strip()
    not_laid = ""
    if tool.around_photo is not None:
        named = [pick.person for pick in tool.picks if isinstance(pick, one_agent_scenes.CastPick)]
        ignored = [
            box
            for box, used in (
                ("on_product", adds_on_product(on_product)),
                ("real_size", bool(tool.real_size.strip())),
                (
                    "product_words",
                    bool(
                        tool.product_words and tool.product_words != one_agent_scenes.NONE_IN_VIEW
                    ),
                ),
                ("product_photo", tool.product_photo is not None),
            )
            if used
        ]
        words = " ".join(
            part.strip()
            for part in (tool.description, group["people_place_light"], tool.change)
            if part.strip()
        )
        made = one_agent_scenes.draw_around_by_default(
            step, tool.around_photo, words, named, ignored
        )
        if isinstance(made, ProducedItem):
            return made
        not_laid = made
    colour = cut_and_send.planned_colour(scene)
    previous = (
        call.model_calls.filter(
            purpose=SHOT_PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="file"
        )
        .order_by("created_at", "pk")
        .first()
    )
    start = None
    left_out = ""
    if previous is None:
        start, left_out = _starting_photo(scene, tool.photo_this_way)
        if start is None:
            # Fix 9: a product shot is never drawn bare-first; the photo it was started with
            # can no longer be sent (excluded or gone meanwhile).
            raise Refused(
                PHOTO_UNUSABLE.format(scene=scene.number, photo=tool.photo_this_way, why=left_out)
                if tool.photo_this_way is not None
                else PHOTO_BLANK.format(scene=scene.number)
            )
    else:
        # On a restart, record the photo that the successful request actually used.
        if (number := previous.handoff.get("details", {}).get("start_from")) is not None:
            file = previous.handoff["pictures"][0]
            start = SelectedPhoto(
                file=file, line=ONE_PHOTO_LINE, library_number=number, original_file=file
            )
    starts = [start] if start is not None else []
    start_from = start.library_number if start is not None else None
    products, other_rows, carried, changes = _reference_rows(scene, tool, start)
    if scene.owner_part is not None:
        one_agent_scenes.prepare_owner_part(scene)
        products, other_rows, carried, changes = _reference_rows(scene, tool, start)
    photos = [
        SelectedPhoto(
            file=as_the_product.sent_as(scene.job, item).file,
            line=f"Image {number}: {line}",
            library_number=item.number,
            original_file=item.file,
        )
        for number, (item, line) in enumerate(products, len(starts) + 1)
    ]
    others = _scene_photos(scene, other_rows, len(starts) + len(photos) + 1)
    cast = _cast(carried, len(starts) + len(photos) + len(others) + 1)
    sent = [*starts, *photos, *others, *cast]
    if len(sent) > page_views.MOST_PICTURES:
        raise Refused(REFERENCE_LIMIT.format(most=page_views.MOST_PICTURES))
    if previous is not None and isinstance(previous.output, dict):
        bare_key = str(previous.output["file"])
        prompt = str(previous.handoff["prompt"])
    else:
        if _filter_refused(call, SHOT_PURPOSE):
            raise Refused(SHOT_REFUSED)
        if step.prompt:
            raise DrawRequestInterrupted
        files = [photo.file for photo in sent]
        lines = [photo.line for photo in sent]
        if start is None:
            # The look line first: writing it also reads the product's size, which decides
            # below whether the product is tiny (on main the wide picture wrote it before any
            # shot).
            look = product_look.drawing_line(scene.job)
            # A tiny product's enlarged real main part goes last, for its shape (#1625).
            guides = product_guides.for_drawing(
                scene.job, (photo.library_number for photo in photos), len(files)
            )
            lines.extend(product_guides.lines(guides, len(files) + 1))
            files.extend(guide.file for guide in guides)
        else:
            # Fix 9: the product comes from image 1 alone, not from written looks or guides.
            look = ""
        # A later shot matches the first shot's table, props and light; left out, never
        # refused, when the picture model's reference limit is already reached.
        if tool.index and len(files) < page_views.MOST_PICTURES:
            match = _first_shot_picture(call, group)
            if match is not None:
                files.append(match)
                lines.append(
                    (MATCH_ONE_PHOTO_LINE if start is not None else MATCH_LINE).format(
                        number=len(files)
                    )
                )
        description, *rest = _shot_lines(each)
        redo_line = START_PHOTO_REDO_CHANGE if start is not None else REDO_CHANGE_LINE
        recolour = other_colour(scene, start) if start is not None else ""
        prompt = (
            with_ad_look(
                scene.job,
                "\n".join(
                    part
                    for part in [
                        *lines,
                        f"Draw one new photo: {description}",
                        f"People, place and light: {group['people_place_light']}",
                        ON_PRODUCT_LINE.format(on_product=on_product)
                        if adds_on_product(on_product)
                        else "",
                        *rest,
                        f"Product setting: {scene.product_setting}"
                        if scene.product_setting
                        else "",
                        f"Shot distance: {scene.distance}." if scene.distance else "",
                        redo_line.format(change=tool.change) if tool.change else "",
                        ONE_PHOTO_PRODUCT,
                        ONE_PHOTO_COLOUR.format(colour=recolour) if recolour else "",
                        ONE_PHOTO_SCENE,
                        ONE_PHOTO_END,
                    ]
                    if part
                ),
            )
            if start is not None
            else with_ad_look(
                scene.job,
                "\n".join(
                    part
                    for part in [
                        *lines,
                        "Draw this one shot as one complete, sharp vertical phone photo.",
                        f"People, place and light: {group['people_place_light']}",
                        f"This shot: {description}",
                        START_PHOTO_MOMENT if start is not None else BARE_LINE,
                        ON_PRODUCT_LINE.format(on_product=on_product)
                        if start is not None and on_product
                        else "",
                        *rest,
                        f"Product setting: {scene.product_setting}"
                        if scene.product_setting
                        else "",
                        f"Shot distance: {scene.distance}." if scene.distance else "",
                        redo_line.format(change=tool.change) if tool.change else "",
                        look,
                        PRODUCT_DESIGN_LINE,
                    ]
                    if part
                ),
            )
        )
        if not SceneStep.objects.filter(
            pk=step.pk, status=SceneStep.Status.RUNNING, taken_at=step.taken_at, prompt=""
        ).update(prompt=prompt):
            raise DrawRequestInterrupted
        with step_lines.showing(scene.job, step_lines.MAKING_STARTING_PICTURE, scene_step=step):
            if not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists():
                picture_progress.start(call, EDIT_SIZE, step=step)
            try:
                bare_key = edit_picture(
                    job=scene.job,
                    purpose=SHOT_PURPOSE,
                    prompt=prompt,
                    pictures=files,
                    details={
                        "group": group["group"],
                        "scene": scene.number,
                        **({"start_from": start_from} if start_from is not None else {}),
                    },
                )
            except BlockedBySafetyFilter:
                notices.post_refused_by_the_filter(
                    scene.job, "the scene's selected photos", "no starting picture was drawn"
                )
                raise Refused(SHOT_REFUSED) from None
    key = bare_key
    small_zoom: dict[str, Any] | None = None
    if start is not None and settings.ZOOM_SMALL_AFTER_DRAW:
        # Fix 9 item 5: a small product is redrawn the zoom way from the shot's one photo,
        # before the check; the app decides, never the agent.
        zoomed = part_fix.zoom_small(scene.job, key, start.file, scene=scene.number)
        if zoomed is not None:
            small_zoom = {**zoomed.record, "kept": bool(zoomed.key), "reason": zoomed.reason}
            if zoomed.key:
                key = zoomed.key
    if start is None and adds_on_product(on_product):
        key, added = _add_on_product(step, scene, group, photos, bare_key, on_product)
        prompt = f"{prompt}\n\n{THEN_EDITED}\n{added}"

    def checked(picture: str) -> dict[str, Any]:
        return check(
            scene.job,
            picture,
            # Fix 9: the check sees the ONE photo the picture was drawn from.
            [start] if start is not None else photos,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="starting picture",
            drawn=True,
        )

    ruling = checked(key)
    # Fix 9 (Julian, Dec 19): a one-photo shot gets the same two nets as a bare-first one; the
    # recheck stays the one-photo check.
    redrawn = product_redraw.on_product_flag(
        scene.job,
        key,
        ruling,
        recheck=checked,
        colour=colour or "",
        scene=scene.number,
        one=(
            (start.library_number, start.file)
            if start is not None and start.library_number is not None
            else None
        ),
    )
    # A shot drawn next to a person is brought to the product's true size (spec #1640 part 5.8).
    sized = drawn_size.size_drawn(scene.job, redrawn.file)
    told = [line for line in (not_laid, redrawn.line) if line]
    if sized is not None and sized.line:
        told.append(sized.line)
    if start_from is not None:
        told.append(STARTED_FROM_PHOTO.format(number=start_from))
    elif left_out:
        assert tool.photo_this_way is not None
        told.append(_record_left_out(scene, tool.photo_this_way, left_out))
    return keep_picture(
        call,
        sized.file if sized is not None else redrawn.file,
        prompt=prompt,
        window=window,
        ruling=redrawn.ruling,
        # The bare picture and the tiny-product guides are never among the sent photos: a
        # sent picture with no library number reads as a drawn place, and filming would then
        # call the starting picture out of date (jobs.scene_pictures.matches).
        photos=sent,
        colour=colour,
        form={
            "description": tool.description,
            "wide": {
                "group": group["group"],
                "index": tool.index,
                "redo_change": tool.change or None,
            },
            **(
                {"start_from": start_from}
                if start_from is not None
                else {"bare_first": {"bare_key": bare_key, "on_product": on_product}}
            ),
            **({"body_size": sized.record} if sized is not None else {}),
            **({"small_zoom": small_zoom} if small_zoom is not None else {}),
        },
        step=step,
        previous_picture=current_picture(call),
        code_changes=(*changes, *told),
        product_redraw=redrawn.record,
    )


def _first_shot_picture(call: ToolCall, group: dict[str, Any]) -> str | None:
    """The final picture of the group's first shot: the newest succeeded one, so a redo takes the
    first shot's newest picture and does not wait for a redo of it still running. While it is
    drawn, looked for every MATCH_LOOK_SECONDS; None once its draw step ended without a picture
    or MATCH_WAIT_SECONDS are up."""
    first = group["shots"][0]
    final = Q(purpose=SHOT_PURPOSE)
    if adds_on_product(str(first.get("on_product") or "")):
        final = Q(purpose=ADD_PURPOSE) | Q(
            purpose=SHOT_PURPOSE, handoff__details__start_from__isnull=False
        )
    # Narrowed to this ad's calls (an indexed key) before the details are read, every look.
    job_id = call.job_id
    assert job_id is not None
    deadline = monotonic() + MATCH_WAIT_SECONDS
    while True:
        found = (
            ModelCall.objects.filter(
                final,
                outcome=ModelCall.Outcome.SUCCEEDED,
                output__has_key="file",
                job_id=job_id,
                handoff__details__group=group["group"],
                handoff__details__scene=first["scene"],
            )
            .order_by("-created_at", "-pk")
            .first()
        )
        kept = (
            ProducedItem.objects.filter(
                job_id=job_id,
                kind=ProducedItem.Kind.STARTING_PICTURE,
                step__tool_call__tool=SHOT_TOOL,
                step__tool_call__arguments__wide__group=group["group"],
                step__tool_call__arguments__index=0,
                sent__form__how=draw_around.HOW,
                sent__form__by_default=True,
            )
            .order_by("-created_at", "-pk")
            .first()
        )
        if kept is not None and (found is None or kept.created_at >= found.created_at):
            return kept.file
        if found is not None and isinstance(found.output, dict):
            return str(found.output["file"])
        # A failed attempt alone does not end the wait: the gateway tries a picture again,
        # and a call that fails for good ends the first shot's step.
        if _first_shot_ended(call, group) or monotonic() > deadline:
            return None
        sleep(MATCH_LOOK_SECONDS)


def _first_shot_ended(call: ToolCall, group: dict[str, Any]) -> bool:
    """Whether the group's first shot's newest draw step has ended (failed, refused before any
    paid call, or cancelled by a pause): its picture will not come."""
    newest = (
        SceneStep.objects.filter(
            tool_call__session=call.session_id,
            tool_call__tool=SHOT_TOOL,
            tool_call__arguments__wide__group=group["group"],
            tool_call__arguments__index=0,
        )
        .order_by("-pk")
        .values_list("status", flat=True)
        .first()
    )
    return newest is not None and newest != SceneStep.Status.RUNNING


def _filter_refused(call: ToolCall, purpose: str) -> bool:
    """Whether the safety filter already refused a `purpose` call of this shot: never asked
    again."""
    return call.model_calls.filter(
        purpose=purpose, error__startswith=f"{BlockedBySafetyFilter.__name__}:"
    ).exists()


def _add_on_product(
    step: SceneStep,
    scene: Scene,
    group: dict[str, Any],
    photos: list[SelectedPhoto],
    bare_key: str,
    on_product: str,
) -> tuple[str, str]:
    """Call 2: what on_product names added to the bare picture `bare_key`, the product kept as
    drawn; the added picture's key and its request. A run picked up after a restart keeps the
    added picture it already has, and a refused one is not asked again."""
    call = step.tool_call
    done = (
        call.model_calls.filter(
            purpose=ADD_PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="file"
        )
        .order_by("created_at", "pk")
        .first()
    )
    if done is not None and isinstance(done.output, dict):
        return str(done.output["file"]), str(done.handoff["prompt"])
    if _filter_refused(call, ADD_PURPOSE):
        raise Refused(ADD_REFUSED.format(scene=scene.number))
    shown = photos[:ADD_PHOTOS]
    prompt = with_ad_look(
        scene.job,
        "\n".join(
            part
            for part in [
                ADD_KEEP_LINE,
                f"Add only this: {on_product}",
                *(ADD_PHOTO_LINE.format(number=number) for number in range(2, len(shown) + 2)),
                product_look.drawing_line(scene.job),
                PRODUCT_DESIGN_LINE,
            ]
            if part
        ),
    )
    with step_lines.showing(scene.job, step_lines.MAKING_STARTING_PICTURE, scene_step=step):
        try:
            key = edit_picture(
                job=scene.job,
                purpose=ADD_PURPOSE,
                prompt=prompt,
                pictures=[bare_key, *(photo.file for photo in shown)],
                details={"scene": scene.number, "bare_key": bare_key, "group": group["group"]},
            )
        except BlockedBySafetyFilter:
            notices.post_refused_by_the_filter(
                scene.job, "the scene's bare picture", "nothing was added to the product"
            )
            raise Refused(ADD_REFUSED.format(scene=scene.number)) from None
    return key, prompt
