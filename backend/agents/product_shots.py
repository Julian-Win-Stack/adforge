"""Draw and check each product shot with one real shop photo (shots saved before Dec 22 2026
may still draw around their kept photo).

Each shot is code's own call (`SHOT_TOOL`, agent `PRODUCT_SHOT_AGENT`) with a starting-picture
step of its scene, so it is checked, kept and given to the Producer as any drawn picture is; the
call itself never enters the Producer's conversation, which holds only its one draw_product_shots
call.

Without a wide picture, what the words leave open (the table, loose props, the light) would
drift from shot to shot, so every later shot of a call also sends the first shot's final picture
to match those only, waiting for it while it is drawn (spec #1688 part 16.7)."""

import re
from dataclasses import dataclass
from time import monotonic, sleep
from typing import Any, Literal, Self

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationInfo, model_validator

from adforge import file_store
from chat.models import Message
from gateway.gateway import charged_to, edit_picture
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import (
    as_the_product,
    cast,
    cut_and_send,
    draw_around,
    drawn_size,
    face_swap,
    frame_words,
    joined_pages,
    key_moment,
    library_items,
    notices,
    owner_parts,
    product_guides,
    product_look,
    real_pictures,
    scene_references,
    side_check,
    step_lines,
)
from jobs.library import (
    CustomerPhoto,
    GraphicCut,
    LibraryEntry,
    LookFrame,
    OwnerPhoto,
    PagePhoto,
    TrueCrop,
    library_of,
    shown_as_it_is,
)
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import ONE_PHOTO_FACT, PICTURE_FIX_FACTS
from jobs.plan_form import LIGHT_PER_SHOT, OWNER_ASKED_FOR_BOX, restoring_archived_plan
from jobs.scene_look import light_per_shot, setting_line, with_ad_look

from . import hard_list, one_agent_changes, one_agent_scenes
from .loop import Refused
from .models import PRODUCT_SHOT_AGENT, ToolCall
from .producer_common import AdTool, _a_planned_scene
from .scene_agent import (
    lifecycle,
    page_views,
    pieces,
    product_flags,
    product_redraw,
    shot_photo,
    shot_side_after_draw,
)
from .scene_agent.draw_starting_picture import (
    DrawRequestInterrupted,
    current_picture,
    keep_picture,
    swapped,
)
from .scene_agent.photos import COLOUR_PHOTO_LINE as COLOUR_PHOTO_LINE
from .scene_agent.photos import (
    CUSTOMER_PHOTO_LINE,
    REPLACEMENT_PHOTO,
    SelectedPhoto,
    one_photo,
    record_customer_source,
)
from .scene_agent.photos import ONE_PHOTO_LINE as ONE_PHOTO_LINE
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
START_PHOTO_BOX = (
    "The library number of the ONE real photo this shot is drawn from, a shop photo or a "
    "customer's photo. Choose the photo that shows the product from the side the shot's camera "
    "sees, whatever the person in it is doing, with the product's own shape as the shot needs "
    "it (bent, folded or opened only when the shot shows it so), the one that shows the most of "
    "what the camera will see, with the product largest and sharpest. Null takes the photo the "
    "plan names for the scene."
)
REDO_PHOTO_BOX = (
    "Leave null to draw again from the shot's photo. A library number here replaces it with "
    "a shop photo or a customer's photo: "
    "the photo that shows the product from the side the shot's camera sees, the one that "
    "shows the most of what the camera will see."
)
PHOTO_BLANK = (
    "Scene {scene}: photo_this_way is blank. Name the library number of the one shop "
    "photo this shot is drawn from. Nothing was drawn."
)
PHOTO_CAPTIONS_UNCHECKED = "Its burned-in words could not be checked."
PHOTO_CAPTIONS_ON_PRODUCT = "It has burned-in words over the product."
PHOTO_CAPTIONS_NOT_ERASED = "Its burned-in words could not be erased."
PHOTO_CAPTION_FAILURE = "Scene {scene}: library photo {photo} was left out of the shot. {why}"
PHOTO_UNUSABLE = (
    "Scene {scene}: library photo {photo} can't start this shot. {why} Name another shop "
    "photo in photo_this_way. Nothing was drawn."
)
ONE_PHOTO_PRODUCT = (
    "The product is exactly the one in image 1, seen from the same side: every part, mark, zip, "
    "strip and piece of lettering keeps its shape, its size and its place on the product. "
    "Draw no part of the product that image 1 does not show. Add no logo, text or part."
)
ONE_PHOTO_COLOUR = "Draw the product in {colour}."
# A joined product (jobs.joined_pages) worn whole: one photo of each piece, no piece the lesser.
# No image number but 1 is named, as a side redraw renumbers the images after the first.
PIECE_SENT_LINE = "The {name}, a real photo of it, worn together with {others}."
JOINED_PRODUCT = (
    "The product is {names}, worn together. The {first} is exactly the one in image 1, seen from "
    "the same side, and every other piece is exactly the one in its own image: every part, mark, "
    "zip, strip and piece of lettering of each keeps its shape, its size and its place on that "
    "piece. Keep the pieces apart: nothing of one goes onto another. Draw no part of a piece that "
    "its own image does not show. Add no logo, text or part."
)
JOINED_COLOUR = "Draw the {name} in {colour}."
JOINED_SCENE = (
    "Take the person, the place and the light from this shot's words and the other images. "
    "Do not copy the background or person of any product photo."
)
JOINED_MATCH = (
    "Image {number}: an earlier shot of this same ad. Match its table, background props, "
    "cloth, loose things and light only. The product comes from its own images alone, not from "
    "this picture."
)
ONE_PHOTO_SCENE = (
    "Take the person, the place and the light from this shot's words and the other images. "
    "Do not copy image 1's background or person."
)
ONE_PHOTO_END = "One complete, sharp vertical photo. No text added."
ONE_PHOTO_MATCH = (
    "Image {number}: an earlier shot of this same ad. Match its table, background props, "
    "cloth, loose things and light only. The product comes from image 1 alone, not from "
    "this picture."
)
# The same lines for a plan whose product changes the light or the look (LIGHT_PER_SHOT).
_OWN_LIGHT = (
    "Match its table, background props, cloth and loose things only. The light and the look can "
    "be different in this shot: take them from this shot's words, not from this picture. "
)
JOINED_MATCH_OWN_LIGHT = (
    f"Image {{number}}: an earlier shot of this same ad. {_OWN_LIGHT}"
    "The product comes from its own images alone, not from this picture."
)
ONE_PHOTO_MATCH_OWN_LIGHT = (
    f"Image {{number}}: an earlier shot of this same ad. {_OWN_LIGHT}"
    "The product comes from image 1 alone, not from this picture."
)
_OWN_LIGHT_SCENE = (
    "Take the person and the place from this shot's words and the other images, and the light "
    "and the look from this shot's words only. "
)
JOINED_SCENE_OWN_LIGHT = (
    f"{_OWN_LIGHT_SCENE}Do not copy the background or person of any product photo."
)
ONE_PHOTO_SCENE_OWN_LIGHT = f"{_OWN_LIGHT_SCENE}Do not copy image 1's background or person."
ONE_PHOTO_DESCRIPTION = "Draw one new photo: {description}"
PEOPLE_PLACE_LIGHT = "People, place and light: {words}"
# Sent before Dec 22 2026, while code kept a keepable plan photo and drew the scene around it.
OLD_PRODUCT_SHOT_AROUND_FACT = (
    "When a scene's plan names in photo_this_way a shop photo that shows the whole product, "
    "code keeps that picture and draws the scene around it. If it shows the shop's own person "
    "and this ad has its own cast, code draws from that photo with the ad's person instead, "
    "unless the photo is the one a cast member was made from. To draw a keepable shot new "
    "instead, change the scene's plan first (edit_scene)."
)
PRODUCT_SHOT_AROUND_FACT = (
    "This tool always draws a new picture from the shot's photo, also when that photo could "
    "be kept as it is. To keep a real picture itself and have the scene drawn around it, use "
    "use_shop_photo with that library_item and method draw_around."
)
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
ON_PRODUCT_LINE = "What touches, holds or lies on the product: {on_product}"
STARTED_FROM_PHOTO = "Drawn starting from library photo {number}."
STARTED_FROM_CUSTOMER_PHOTO = (
    "Scene {scene}: library photo {photo} is a customer's photo, so the shot was drawn from "
    "it and nothing of the photo itself is in the picture."
)
START_PHOTO_LEFT_OUT = (
    "Code ignored library photo {photo} for scene {scene}'s photo_this_way. {why}"
)
START_PHOTO_UNAVAILABLE = "It is not among the ad's original library items."
START_PHOTO_EXCLUDED = "The owner excluded this photo for the scene."
START_PHOTO_OWNER_REFERENCE = "This owner photo is a scene reference, not a photo of the product."
SAVED_SHOT_PHOTO_CHANGED = "The saved shot was drawn from an earlier file for this library photo."
REFERENCE_LIMIT = (
    "The picture model takes at most {most} reference photos, including the product photos, "
    "cast portraits and place."
)
START_PHOTO_REDO_CHANGE = "Change: {change}"
SIDE_CHECK_REDO = "{description}\nChange: {change}"
SIDE_SOURCE_CHANGED = (
    "The shot's source photo changed before drawing. Read the current plan and choose its photo."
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
# A later shot looks for the first shot's final picture every MATCH_LOOK_SECONDS, at most
# MATCH_WAIT_SECONDS, then draws without it. All shots start together; the worker runs many
# steps at once, so a waiting shot does not hold the first one back.
MATCH_LOOK_SECONDS = 3
MATCH_WAIT_SECONDS = 420
PIECE_PHOTO_LINE = "{line} It is the piece in library photo {number}."
PIECE_LINE = " This {what} shows the piece in library photo {number}."

TOLD = (
    "Draw an ad's product shots, the shots whose starting picture shows the product, in one "
    "call. Code draws each shot alone at full size from ONE real photo, named in "
    "photo_this_way, plus the cast pictures and your words; no other product photo is sent. "
    f"{ONE_PHOTO_FACT} "
    "Pick the photo that shows the product from the side the shot's camera sees, whatever the "
    "person in it is doing, with the product's own shape as the shot needs it (bent, folded or "
    "opened only when the shot shows it so), the one that shows the most of what the camera "
    "will see, with the product largest and sharpest. "
    "When no photo shows that side, turning the camera or changing the action to a side a photo "
    "shows keeps the product right. People, clothes, room and light stay matched from shot to shot "
    "through people_place_light, written once for all the shots, and the cast pictures. Each "
    "full-size picture is checked against its one photo and arrives like a drawn picture, ready to "
    "film. Shots in different places can be listed together, each with its place in its own "
    "description. A shot that does not show the product is drawn with draw_scene_picture. A bad "
    "shot is redone alone with redo in place of shots: code draws only that shot again, with your "
    "change; the other shots stay as they are. "
    f"{one_agent_scenes.MATCH_FACT} "
    "Write where the product is, how it is held or worn and how big it is in the frame, and "
    "leave what it looks like to the photo: a look written in words gives the picture model a "
    "second description to choose from. "
    f"{PRODUCT_SHOT_AROUND_FACT}"
)
STARTED = (
    "Started scenes {scenes}. Each drawn starting picture uses one shop photo, is checked "
    "against it and arrives on its own."
)
STARTED_WITH_CUSTOMER_PHOTOS = (
    "Started scenes {scenes}. Each drawn starting picture uses its one photo, is checked "
    "against it and arrives on its own."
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
    photo_this_way: int | None = Field(description=START_PHOTO_BOX)
    owner_asked_for: str | None = Field(default=None, description=OWNER_ASKED_FOR_BOX)
    same_picture_reason: str = Field(default="", description=SAME_PICTURE_REASON_HELP)
    drawn_because: str = Field(default="", description=one_agent_scenes.DRAWN_BECAUSE_BOX)


class Redo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    change: str = Field(description="What to change in this shot.")
    photo_this_way: int | None = Field(default=None, description=REDO_PHOTO_BOX)
    owner_asked_for: str | None = Field(default=None, description=OWNER_ASKED_FOR_BOX)
    same_picture_reason: str = Field(default="", description=SAME_PICTURE_REASON_HELP)
    drawn_because: str = Field(default="", description=one_agent_scenes.DRAWN_BECAUSE_BOX)


@dataclass
class _DrawPreparation:
    job: Job
    plans: dict[int, tuple[int, str, str, int | None, str]]
    originals: dict[int, LibraryEntry]
    groups: list[tuple[dict[str, Any], dict[int, str]]]
    start_photos: dict[int, int]
    # Shots drawn from the plan's keepable photo: no drawing limit, as when they were drawn around.
    keepable: set[int]
    side_questions: list[tuple[int, int, str, str]]
    owner_quotes: dict[int, str]
    replacements: dict[int, SelectedPhoto]
    ignored: list[tuple[Scene, int, str]]
    changes: list[str]


class DrawProductShots(AdTool):
    __doc__ = TOLD

    name = "draw_product_shots"
    form_version = 3
    people_place_light: str = Field(
        default="",
        description="The people, the place and the light, written once for all the shots. When "
        "the story moves to another place, leave the places out of this box and write each one, "
        "with what makes it look different, in its own shots' descriptions. When the plan's place "
        f"box starts with '{LIGHT_PER_SHOT}', leave out the light and look the product changes and "
        "write each shot's own in its description. "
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

    @model_validator(mode="before")
    @classmethod
    def _old_photo_box(cls, data: Any, info: ValidationInfo) -> Any:
        context = info.context or {}
        if (
            isinstance(data, dict)
            and context.get("restarted")
            and context.get("form_version", 0) < cls.form_version
            and isinstance(data.get("shots"), list)
        ):
            return {
                **data,
                "shots": [
                    {"photo_this_way": None, **shot} if isinstance(shot, dict) else shot
                    for shot in data["shots"]
                ],
            }
        return data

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
        while True:
            # A restarted parent whose child steps committed has already admitted its shots.
            if self._started(call):
                call.refresh_from_db(fields=["result"])
                return call.result
            prepared = self._prepare(call, named)
            refusals, quote_notes = self._check_sides(call, prepared)
            with transaction.atomic():
                locked = {
                    number: one_agent_scenes.locked_scene(
                        call, number, ad=self.ad, needs_clip=False
                    )
                    for number in scenes
                }
                if self._started(call):
                    call.refresh_from_db(fields=["result"])
                    return call.result
                job = Job.with_dropped.select_related("product").get(pk=prepared.job.pk)
                if (
                    prepared.plans
                    != {number: _admission_plan(scene) for number, scene in locked.items()}
                    or prepared.originals != _originals(job)
                    or prepared.job.product.product_name != job.product.product_name
                    or cast.members(prepared.job) != cast.members(job)
                    or (self.redo and prepared.groups != self._redone(call, job))
                    or prepared.replacements != self._replacements(locked)
                ):
                    continue
                for scene in locked.values():
                    one_agent_changes.refuse_until_look_checked(scene)
                if not refusals:
                    return self._start_prepared(call, prepared, locked, quote_notes)
            # Keep the notices after the admission transaction so a refusal cannot roll them back.
            findings = [*refusals, *(note for note in quote_notes.values() if not note.owner_asked)]
            for finding in findings:
                finding.record(job)
            raise Refused(side_check.refusal(job, [finding.line for finding in findings]))

    def _started(self, call: ToolCall) -> bool:
        return ToolCall.objects.filter(
            session=call.session, call_id__startswith=f"{call.call_id}~"
        ).exists()

    def _replacements(self, scenes: dict[int, Scene]) -> dict[int, SelectedPhoto]:
        replacements: dict[int, SelectedPhoto] = {}
        for redo in self.redo:
            if redo.photo_this_way is not None:
                continue
            picture = product_look.current_starting_picture(scenes[redo.scene].pk)
            inherited = one_photo(picture) if picture is not None else None
            if inherited is not None and inherited.replaced:
                replacements[redo.scene] = inherited.source
        return replacements

    def _prepare(self, call: ToolCall, named: list[Shot] | list[Redo]) -> _DrawPreparation:
        # Resolve precisely the sources workers will use, before taking the ad lock.
        scenes = {each.scene: _a_planned_scene(call, each.scene, ad=self.ad) for each in named}
        job = scenes[named[0].scene].job
        job.refresh_from_db()
        for scene in scenes.values():
            scene.job = job
            one_agent_changes.refuse_until_look_checked(scene)
        plans = {number: _admission_plan(scene) for number, scene in scenes.items()}
        changes: list[str] = []
        groups = self._groups(call, job, changes) if self.shots else self._redone(call, job)
        for scene in scenes.values():
            one_agent_scenes.require_idle_scene(scene)
        originals = _originals(job)
        start_photos: dict[int, int] = {}
        keepable_scenes: set[int] = set()
        questions: list[tuple[int, int, str, str]] = []
        owner_quotes: dict[int, str] = {}
        replacements = self._replacements(scenes)
        ignored: list[tuple[Scene, int, str]] = []
        use_plan_photo = not self._restarted or call.form_version >= DRAW_AROUND_FORM_VERSION
        grouped = {
            entry["scene"]: (group, entry, wanted[entry["scene"]])
            for group, wanted in groups
            for entry in group["shots"]
            if entry["scene"] in wanted
        }
        for each in named:
            scene = scenes[each.scene]
            owner_quotes[each.scene] = (each.owner_asked_for or "").strip() or scene.owner_asked_for
            group, entry, change = grouped[each.scene]
            override = each.photo_this_way
            drawn_because = each.drawn_because
            words = _side_words(entry["description"].strip(), change)
            replacement = replacements.get(each.scene)
            if replacement is not None:
                product_flags.refuse_another_drawing(
                    call, scene, product_flags.drawing_limit(scene)
                )
                one_agent_scenes.refuse_unexplained_draw(scene, drawn_because)
                number = replacement.library_number
                assert number is not None
                start_photos[each.scene] = number
                if real_pictures.shows_the_product(scene):
                    questions.append(
                        (each.scene, number, replacement.original_file or replacement.file, words)
                    )
                continue
            saved_redo = isinstance(each, Redo) and scene.plan_photo_this_way is not None
            if saved_redo and override is None and scene.photo_this_way.isdecimal():
                override = int(scene.photo_this_way)
            planned = one_agent_scenes.planned_photo(scene) if use_plan_photo else None
            flags = product_flags.drawing_limit(scene)
            keepable, why = self._keepable_plan_photo(
                scene, planned, override, originals, group, flags, saved_redo=saved_redo
            )
            if why == real_pictures.SHOP_PERSON_WHY:
                # Drawing is the way to show the ad's person in place of the shop's own.
                drawn_because = drawn_because.strip() or why
            if keepable:
                keepable_scenes.add(each.scene)
            else:
                # A drawing from the plan's keepable photo was never held to these two refusals
                # (it used to be drawn around); it still isn't.
                product_flags.refuse_another_drawing(call, scene, flags)
                one_agent_scenes.refuse_unexplained_draw(scene, drawn_because)
            number = _resolve_one_photo(scene, override, planned, originals, ignored)
            if real_pictures.shows_the_product(scene):
                questions.append((each.scene, number, originals[number].file, words))
            start_photos[each.scene] = number
        return _DrawPreparation(
            job,
            plans,
            originals,
            groups,
            start_photos,
            keepable_scenes,
            questions,
            owner_quotes,
            replacements,
            ignored,
            changes,
        )

    @staticmethod
    def _keepable_plan_photo(
        scene: Scene,
        planned: int | None,
        override: int | None,
        originals: dict[int, LibraryEntry],
        group: dict[str, Any],
        flags: int,
        *,
        saved_redo: bool,
    ) -> tuple[bool, str]:
        """Whether this shot draws from the plan's own photo and that photo could be kept as it
        is, and why not when the photo was looked at."""
        if (
            planned is None
            or saved_redo
            or override not in (None, planned)
            or _start_photo_problem(scene, planned, originals.get(planned))
            or _customer_photo(originals.get(planned))
        ):
            return False, ""
        person = one_agent_scenes.around_person(scene, [pick["person"] for pick in group["cast"]])
        with charged_to(None):
            keep, why = one_agent_scenes.around_picture(
                scene,
                planned,
                person,
                saved_only=flags >= product_flags.SECOND_FLAG,
                match_cast=True,
            )
        return keep is not None, why

    def _side_check_enabled(self) -> bool:
        return (
            settings.SIDE_CHECK_BEFORE_DRAW
            and not self._restarted
            and not restoring_archived_plan()
            and not key_moment.replaying_archived_clip()
        )

    def _check_sides(
        self, call: ToolCall, prepared: _DrawPreparation
    ) -> tuple[list[side_check.Finding], dict[int, side_check.Finding]]:
        refusals: list[side_check.Finding] = []
        notes: dict[int, side_check.Finding] = {}
        if self._side_check_enabled():
            for scene, number, file, words in prepared.side_questions:
                note = side_check.owner_request(
                    call.session,
                    prepared.owner_quotes[scene],
                    through=call.read_up_to,
                    scene=scene,
                    photo=number,
                )
                if note is not None:
                    notes[scene] = note
                    if note.owner_asked:
                        continue
                answer = side_check.ask(prepared.job, file, words, scene=scene)
                refusals.extend(side_check.refusals(scene, number, answer))
        return refusals, notes

    def _start_prepared(
        self,
        call: ToolCall,
        prepared: _DrawPreparation,
        locked: dict[int, Scene],
        quote_notes: dict[int, side_check.Finding],
    ) -> str:
        older_form = self._restarted and call.form_version < SAME_PICTURE_REASON_FORM_VERSION
        for each in self.shots or self.redo:
            if not each.same_picture_reason.strip() and not (
                older_form and "same_picture_reason" not in each.model_fields_set
            ):
                _refuse_reused_photo(call, locked[each.scene], prepared.start_photos[each.scene])
        changes = prepared.changes + [
            _record_left_out(scene, number, why) for scene, number, why in prepared.ignored
        ]
        for number, scene in locked.items():
            if number not in prepared.replacements:
                scene.plan_photo_this_way = scene.planned_product_photo
                scene.photo_this_way = str(prepared.start_photos[number])
                scene.save(update_fields=["photo_this_way", "plan_photo_this_way"])
        checked_sources = (
            {scene: file for scene, _, file, _ in prepared.side_questions}
            if self._side_check_enabled()
            else {}
        )
        for note in quote_notes.values():
            note.record(prepared.job)
        for group, wanted in prepared.groups:
            for index, each in enumerate(group["shots"]):
                number = each["scene"]
                if number in wanted:
                    source = prepared.start_photos[number]
                    _start_shot(
                        call,
                        self.ad,
                        group,
                        index,
                        wanted[number],
                        photo_this_way=source,
                        side_source_file=checked_sources.get(number, ""),
                        replacement=prepared.replacements.get(number),
                        photo_preparation="redo" if self.redo else "draw",
                        no_drawing_limit=number in prepared.keepable,
                        owner_quote_note=quote_notes[number].line if number in quote_notes else "",
                        owner_quote_verified=number in quote_notes
                        and quote_notes[number].owner_asked,
                    )
        started = ", ".join(map(str, locked))
        started_line = (
            STARTED_WITH_CUSTOMER_PHOTOS
            if any(
                _customer_photo(prepared.originals.get(n)) for n in prepared.start_photos.values()
            )
            else STARTED
        )
        call.result = " ".join([started_line.format(scenes=started), *changes])
        call.answer = "made"
        call.save(update_fields=["result", "answer"])
        return call.result

    def _groups(
        self, call: ToolCall, job: Job, changes: list[str]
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
        real = {item.number for item in as_the_product.real_photos(job)}
        shots = []
        for each in self.shots:
            dumped = each.model_dump(
                exclude_none=True,
                exclude={"photo_this_way", "same_picture_reason", "owner_asked_for"},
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

    def _redone(self, call: ToolCall, job: Job) -> list[tuple[dict[str, Any], dict[int, str]]]:
        wanted = {each.scene: each.change.strip() for each in self.redo}
        for scene, change in wanted.items():
            if not change:
                raise Refused(f"Scene {scene}'s change is empty. Say what to change in the shot.")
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
    # Set only on shots started before Dec 22 2026, when code kept a keepable plan photo and
    # drew the scene around it on its own; those saved shots still finish that way.
    around_photo: int | None = None
    # Drawn from the plan's keepable photo: free of the drawing limit, as its draw-around was.
    no_drawing_limit: bool = False
    # Owner redos preserve the exact file the drawing model saw, including caption cleanup.
    source_file: str = ""
    # Admission checks the original library file before the worker prepares the drawing input.
    side_source_file: str = ""
    check_side_on_fallback: bool = False
    fallback_owner_quote: str = ""
    owner_quote_note: str = ""
    owner_quote_verified: bool = False
    replacement_photo: SelectedPhoto | None = None
    photo_preparation: Literal["draw", "redo"] | None = None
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
            flags = product_flags.drawing_limit(scene)
            # Only a saved shot replayed again (bench) still carries a photo to draw around.
            keep, _ = one_agent_scenes.around_picture(
                scene,
                self.around_photo,
                person,
                saved_only=flags >= product_flags.SECOND_FLAG,
                match_cast=True,
            )
            if keep is None:
                if not self.no_drawing_limit:
                    product_flags.refuse_another_drawing(call, scene, flags)
                start = self.replacement_photo
                if start is None:
                    start, _ = _starting_photo(
                        scene, self.photo_this_way, include_retained=bool(self.source_file)
                    )
                _one_photo_rows(scene, self, start)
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
    source_file: str = "",
    side_source_file: str = "",
    owner_quote_note: str = "",
    owner_quote_verified: bool = False,
    replacement: SelectedPhoto | None = None,
    photo_preparation: Literal["draw", "redo"] | None = None,
    no_drawing_limit: bool = False,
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
        **({"source_file": source_file} if source_file else {}),
        **({"side_source_file": side_source_file} if side_source_file else {}),
        **({"owner_quote_note": owner_quote_note} if owner_quote_note else {}),
        **({"owner_quote_verified": True} if owner_quote_verified else {}),
        **({REPLACEMENT_PHOTO: replacement.model_dump(exclude_none=True)} if replacement else {}),
        **({"photo_preparation": photo_preparation} if photo_preparation is not None else {}),
        **({"no_drawing_limit": True} if no_drawing_limit else {}),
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


def _record_left_out(scene: Scene, number: int, why: str) -> str:
    line = START_PHOTO_LEFT_OUT.format(scene=scene.number, photo=number, why=why)
    notices.post_notice(
        scene.job, notices.SHOT_START_PHOTO_LEFT_OUT, line, Message.Level.INFO, scene=scene.number
    )
    return line


def _customer_photo(photo: LibraryEntry | None) -> bool:
    return photo is not None and isinstance(photo.source, CustomerPhoto)


def _admission_plan(scene: Scene) -> tuple[int, str, str, int | None, str]:
    # The held-step fingerprint leaves out admission choices for backward compatibility.
    return (
        scene.pk,
        scene.plan_print(),
        scene.photo_this_way,
        one_agent_scenes.planned_photo(scene),
        scene.owner_asked_for,
    )


def _originals(job: Job, *, include_retained: bool = False) -> dict[int, LibraryEntry]:
    return {
        photo.number: photo
        for photo in library_items.drawing_photos(job, include_retained=include_retained)
    }


def _resolve_one_photo(
    scene: Scene,
    override: int | None,
    planned: int | None,
    originals: dict[int, LibraryEntry],
    ignored: list[tuple[Scene, int, str]],
) -> int:
    saved = int(scene.photo_this_way) if scene.photo_this_way.isdecimal() else None
    choices = dict.fromkeys(n for n in (override, planned, saved) if n is not None)
    if not choices:
        raise Refused(PHOTO_BLANK.format(scene=scene.number))
    problems: dict[int, str] = {}
    for number in choices:
        why = _start_photo_problem(scene, number, originals.get(number))
        if why:
            problems[number] = why
            continue
        ignored.extend((scene, skipped, problem) for skipped, problem in problems.items())
        return number
    number, why = next(iter(problems.items()))
    raise Refused(PHOTO_UNUSABLE.format(scene=scene.number, photo=number, why=why))


def _start_photo_problem(scene: Scene, number: int, photo: LibraryEntry | None) -> str:
    """Keep the existing rules for what a scene can send to the picture model."""
    if photo is None or not library_items.is_drawing_photo(photo):
        return START_PHOTO_UNAVAILABLE
    if why := frame_words.rejected_reason(photo):
        return why
    if number in cut_and_send.in_their_own_colour(scene.job, [photo]):
        return START_PHOTO_OWNER_REFERENCE
    if scene_references.excluded_among(scene, [number]):
        return START_PHOTO_EXCLUDED
    try:
        hard_list.refuse_part_picture_elsewhere(scene, [number])
        hard_list.refuse_how_to_photo(scene.job, [number])
    except Refused as refusal:
        return str(refusal)
    return ""


def _captionless_file(scene: Scene, photo: LibraryEntry, *, saved_only: bool = False) -> str:
    """Prepare an actual drawing input outside the ad lock without changing its library identity."""
    if not saved_only:
        photo = frame_words.draw_source_words(scene.job, photo)
    words = photo.words
    if words is None:
        if frame_words.is_photo(photo) or isinstance(photo.source, LookFrame):
            raise frame_words.WordsRemain(PHOTO_CAPTIONS_UNCHECKED)
        return photo.file
    if words.unchecked:
        raise frame_words.WordsRemain(PHOTO_CAPTIONS_UNCHECKED)
    if any(block.on_product for block in words.blocks):
        raise frame_words.WordsRemain(PHOTO_CAPTIONS_ON_PRODUCT)
    if words.remain:
        raise frame_words.WordsRemain(PHOTO_CAPTIONS_NOT_ERASED)
    # The words on a screen or a page are what the picture shows, so they are not erased.
    if not words.blocks or shown_as_it_is(photo):
        return photo.file
    if saved_only:
        if words.erased and file_store.used(words.erased):
            return words.erased
        raise frame_words.WordsRemain(PHOTO_CAPTIONS_NOT_ERASED)
    file = frame_words.ready_file(scene.job, photo, None)
    if file == photo.file:
        raise frame_words.WordsRemain(PHOTO_CAPTIONS_NOT_ERASED)
    return file


def _caption_failure(scene: Scene, photo: int, why: str) -> None:
    notices.post_notice(
        scene.job,
        notices.SHOT_PHOTO_CAPTIONS_UNAVAILABLE,
        PHOTO_CAPTION_FAILURE.format(scene=scene.number, photo=photo, why=why),
        Message.Level.INFO,
        scene=scene.number,
    )


def _starting_photo(
    scene: Scene,
    number: int | None,
    *,
    clean: bool = False,
    repair_reference: bool = False,
    saved_cleanup_only: bool = False,
    include_retained: bool = False,
) -> tuple[SelectedPhoto | None, str]:
    if number is None:
        return None, ""
    photo = _originals(scene.job, include_retained=include_retained).get(number)
    customer = _customer_photo(photo)
    if (
        repair_reference
        and not customer
        and (photo is None or not library_items.is_original_shop_photo(photo))
    ):
        return None, START_PHOTO_UNAVAILABLE
    if why := _start_photo_problem(scene, number, photo):
        return None, why
    assert photo is not None
    file = photo.file
    if clean:
        try:
            # The automatic choosers reach this only for a winning reference. Fresh
            # customer photos still need their existing caption check before drawing.
            file = _captionless_file(scene, photo, saved_only=saved_cleanup_only and not customer)
        except frame_words.WordsRemain as error:
            _caption_failure(scene, number, str(error))
            return None, str(error)
        if customer:
            file = face_swap.for_scene(scene, photo.model_copy(update={"file": file})).file
    return SelectedPhoto(
        file=file,
        line=CUSTOMER_PHOTO_LINE if customer else ONE_PHOTO_LINE,
        library_number=number,
        original_file=photo.file,
        side=photo.side,
        customer_photo=customer,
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


@dataclass(frozen=True)
class _Worn:
    """A joined product in a shot of its wearer: the piece the shot's own photo shows, and the
    photo sent of each other piece."""

    shown: joined_pages.Piece
    others: list[as_the_product.PiecePhoto]

    @property
    def pieces(self) -> list[joined_pages.Piece]:
        return [self.shown, *(each.piece for each in self.others)]

    def sent(self, job: Job, first: int) -> list[SelectedPhoto]:
        """The other pieces' photos, their lines numbered from Image `first`."""
        return [
            SelectedPhoto(
                file=as_the_product.sent_as(job, each.item).file,
                line=f"Image {number}: "
                + PIECE_SENT_LINE.format(
                    name=each.piece.name,
                    others=joined_pages.names_of(
                        [piece for piece in self.pieces if piece != each.piece]
                    ),
                ),
                library_number=each.item.number,
                original_file=each.item.file,
                piece=each.piece.name,
            )
            for number, each in enumerate(self.others, first)
        ]


def _worn_whole(scene: Scene, tool: ShotPicture, source: SelectedPhoto) -> _Worn | None:
    """The pieces of a joined product a shot of its wearer draws beside `source`'s. None for
    any other product, for a shot of one named piece, and for a shot no wearer of the product
    is in: those are drawn from `source` alone."""
    pieces = joined_pages.pieces_of(scene.job.product)
    if not pieces or tool.product_photo is not None:
        return None
    seen = set(cast.visible(scene))
    if not any(each.wears_product and each.name in seen for each in cast.members(scene.job)):
        return None
    shown = joined_pages.piece_with(pieces, source.library_number)
    photos = as_the_product.piece_photos(
        scene.job,
        scene.job.product_photos,
        leave_out=frozenset(scene_references.excluded(scene)),
    )
    others = [each for each in photos if each.piece != shown]
    return _Worn(shown, others) if others else None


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


def _colour_photo(scene: Scene, source: SelectedPhoto, colour: str) -> LibraryEntry | None:
    if not colour or source.customer_photo:
        return None
    photos = library_items.originals(scene.job)
    item = next((photo for photo in photos if photo.number == source.library_number), None)
    if item is None or item.colour in ("", "none", colour):
        return None
    return next(
        (
            photo
            for photo in photos
            if photo.colour == colour and not _start_photo_problem(scene, photo.number, photo)
        ),
        None,
    )


def _one_photo_rows(
    scene: Scene, tool: ShotPicture, source: SelectedPhoto | None
) -> tuple[PhotoRows, tuple[tuple[ProducedItem, str], ...]]:
    picks, carried, _ = tool.references(scene, check_limit=False, include_product=False)
    originals = {item.number: item for item in library_items.originals(scene.job)}
    own_references = cut_and_send.in_their_own_colour(scene.job, list(originals.values()))
    product = {
        item.number
        for item in originals.values()
        if isinstance(item.source, PagePhoto | GraphicCut | LookFrame)
        or (isinstance(item.source, OwnerPhoto) and item.number not in own_references)
    }
    others = [
        (originals[pick.item], pick.take)
        for pick in picks
        if not pick.as_product
        and pick.item not in product
        and (source is None or originals[pick.item].file != source.file)
    ]
    reserved = one_agent_scenes.pending_part_slot(
        scene, part_missing=owner_parts.part_picture(scene) is None
    )
    colour = _colour_photo(scene, source, cut_and_send.planned_colour(scene)) if source else None
    if 1 + bool(colour) + len(others) + len(carried) + reserved > page_views.MOST_PICTURES:
        raise Refused(REFERENCE_LIMIT.format(most=page_views.MOST_PICTURES))
    return others, carried


def _side_words(description: str, change: str) -> str:
    return SIDE_CHECK_REDO.format(description=description, change=change) if change else description


def _bigger_source(scene: Scene, tool: ShotPicture, number: int) -> SelectedPhoto | None:
    source, _ = _starting_photo(scene, number, clean=True, saved_cleanup_only=True)
    if source is not None:
        try:
            _one_photo_rows(scene, tool, source)
        except Refused:
            # The second colour reference can fill a request whose named source fit.
            return None
    return source


def _check_fallback_side(
    call: ToolCall, scene: Scene, tool: ShotPicture, number: int, file: str
) -> side_check.Finding | None:
    if not (
        settings.SIDE_CHECK_BEFORE_DRAW
        and not side_check.is_worker_pickup()
        and not restoring_archived_plan()
        and not key_moment.replaying_archived_clip()
        and real_pictures.shows_the_product(scene)
    ):
        return None
    note = side_check.owner_request(
        call.session,
        tool.fallback_owner_quote,
        through=call.read_up_to,
        scene=scene.number,
        photo=number,
    )
    if note is not None:
        note.record(scene.job)
        if note.owner_asked:
            return note
    answer = side_check.ask(
        scene.job, file, _side_words(tool.description.strip(), tool.change), scene=scene.number
    )
    refusals = side_check.refusals(scene.number, number, answer)
    if refusals:
        for finding in refusals:
            finding.record(scene.job)
        lines = [finding.line for finding in refusals]
        if note is not None:
            lines.append(note.line)
        raise Refused(side_check.fallback_refusal(scene.job, lines))
    return note


def _draw_one_photo(
    step: SceneStep,
    tool: ShotPicture,
    previous: ModelCall | None,
    not_laid: str,
) -> ProducedItem:
    call = step.tool_call
    scene = step.scene
    window = call.scene_run
    assert window is not None
    group = tool.wide
    colour = cut_and_send.planned_colour(scene)
    preparation = None
    owner_quote_note = tool.owner_quote_note
    owner_quote_verified = tool.owner_quote_verified
    if previous is not None:
        details = previous.handoff["details"]
        owner_quote_note = str(details.get("owner_quote_note") or owner_quote_note)
        owner_quote_verified = bool(details.get("owner_quote_verified", owner_quote_verified))
        sent = [SelectedPhoto.model_validate(photo) for photo in details["selected_photos"]]
        source = sent[0]
        if saved := details.get("source_preparation"):
            preparation = shot_photo.Record.model_validate(saved)
        assert isinstance(previous.output, dict)
        key = str(previous.output["file"])
        prompt = str(previous.handoff["prompt"])
        files = list(previous.handoff["pictures"])
    else:
        if _filter_refused(call, SHOT_PURPOSE):
            raise Refused(SHOT_REFUSED)
        if step.prompt:
            raise DrawRequestInterrupted
        selected = tool.replacement_photo
        if selected is None:
            number = tool.photo_this_way
            if number is None:
                originals = _originals(scene.job, include_retained=True)
                number = _resolve_one_photo(scene, None, tool.around_photo, originals, [])
            # The tool chose this reference when the paid scene step was admitted.
            selected, reason = _starting_photo(scene, number, clean=True, include_retained=True)
            if selected is None:
                raise Refused(PHOTO_UNUSABLE.format(scene=scene.number, photo=number, why=reason))
        source = selected
        if tool.source_file and source.file != tool.source_file:
            notices.post_notice(
                scene.job,
                notices.SHOT_REDO_SOURCE_CHANGED,
                f"Scene {scene.number}: library photo {source.library_number} "
                "changed since the saved draw.",
                Message.Level.INFO,
                scene=scene.number,
            )
            raise Refused(
                PHOTO_UNUSABLE.format(
                    scene=scene.number, photo=source.library_number, why=SAVED_SHOT_PHOTO_CHANGED
                )
            )
        if tool.side_source_file and (source.original_file or source.file) != tool.side_source_file:
            notices.post_notice(
                scene.job,
                notices.SHOT_SIDE_SOURCE_CHANGED,
                f"Scene {scene.number}: library photo {source.library_number} "
                "changed after the side check.",
                Message.Level.INFO,
                scene=scene.number,
            )
            raise Refused(SIDE_SOURCE_CHANGED)
        if not_laid and tool.check_side_on_fallback:
            assert source.library_number is not None
            fallback_note = _check_fallback_side(
                call, scene, tool, source.library_number, source.file
            )
            if fallback_note is not None:
                owner_quote_note = fallback_note.line
                owner_quote_verified = fallback_note.owner_asked
        draw_file = source.file
        if settings.BIGGER_PHOTO_BEFORE_DRAW and tool.photo_preparation is not None:
            source, draw_file, preparation = shot_photo.prepare(
                scene,
                source,
                _side_words(tool.description.strip(), tool.change),
                look=tool.photo_preparation == "draw",
                drawing_source=lambda number: _bigger_source(scene, tool, number),
            )
        if scene.owner_part is not None:
            one_agent_scenes.prepare_owner_part(scene)
        others, cast_picks = _one_photo_rows(scene, tool, source)
        sent = [source]
        extra = _colour_photo(scene, source, colour)
        if extra is not None:
            try:
                colour_file = _captionless_file(scene, extra)
            except frame_words.WordsRemain as error:
                _caption_failure(scene, extra.number, str(error))
                extra = None
            else:
                sent.append(
                    SelectedPhoto(
                        file=colour_file,
                        line=f"Image 2: {COLOUR_PHOTO_LINE.format(colour=colour)}",
                        library_number=extra.number,
                        original_file=extra.file,
                    )
                )
        worn = _worn_whole(scene, tool, source)
        beside = worn.sent(scene.job, len(sent) + 1) if worn else []
        if len(sent) + len(beside) + len(others) + len(cast_picks) > page_views.MOST_PICTURES:
            raise Refused(REFERENCE_LIMIT.format(most=page_views.MOST_PICTURES))
        sent.extend(beside)
        sent.extend(_scene_photos(scene, others, len(sent) + 1))
        sent.extend(_cast(cast_picks, len(sent) + 1))
        records = [photo.model_dump(exclude_none=True) for photo in sent]
        # The crop goes only to the draw. The handoff keeps the whole evidence for a pickup.
        files = [draw_file, *(photo.file for photo in sent[1:])]
        lines = [photo.line for photo in sent]
        if tool.index and len(files) < page_views.MOST_PICTURES:
            if match := _first_shot_picture(call, group):
                files.append(match)
                lines.append(
                    match_line(scene.job, joined=worn is not None).format(number=len(files))
                )
        each = group["shots"][tool.index]
        on_product = str(each.get("on_product") or "").strip()
        description, *rest = _shot_lines({**each, "product_photo": None})
        scene_words = "\n".join(
            filter(
                None,
                [
                    *lines,
                    ONE_PHOTO_DESCRIPTION.format(description=description),
                    PEOPLE_PLACE_LIGHT.format(words=group["people_place_light"]),
                    ON_PRODUCT_LINE.format(on_product=on_product)
                    if adds_on_product(on_product)
                    else "",
                    *rest,
                    setting_line(scene),
                    f"Shot distance: {scene.distance}." if scene.distance else "",
                    START_PHOTO_REDO_CHANGE.format(change=tool.change) if tool.change else "",
                ],
            )
        )
        prompt = "\n".join(
            filter(
                None,
                [
                    with_ad_look(scene.job, scene_words),
                    JOINED_PRODUCT.format(
                        names=joined_pages.names_of(worn.pieces), first=worn.shown.name
                    )
                    if worn
                    else ONE_PHOTO_PRODUCT,
                    ""
                    if extra is None
                    else JOINED_COLOUR.format(name=worn.shown.name, colour=colour)
                    if worn
                    else ONE_PHOTO_COLOUR.format(colour=colour),
                    scene_line(scene.job, joined=worn is not None),
                    ONE_PHOTO_END,
                ],
            )
        )
        if not SceneStep.objects.filter(
            pk=step.pk, status=SceneStep.Status.RUNNING, taken_at=step.taken_at, prompt=""
        ).update(prompt=prompt):
            raise DrawRequestInterrupted
        if preparation is not None:
            preparation.note(scene)
        record_customer_source(scene, source)
        with step_lines.showing(scene.job, step_lines.MAKING_STARTING_PICTURE, scene_step=step):
            try:
                key = edit_picture(
                    job=scene.job,
                    purpose=SHOT_PURPOSE,
                    prompt=prompt,
                    pictures=files,
                    details={
                        "group": group["group"],
                        "scene": scene.number,
                        "start_from": source.library_number,
                        "selected_photos": records,
                        **(
                            {"source_preparation": preparation.model_dump(mode="json")}
                            if preparation is not None
                            else {}
                        ),
                        **({"owner_quote_note": owner_quote_note} if owner_quote_note else {}),
                        **({"owner_quote_verified": True} if owner_quote_verified else {}),
                    },
                )
            except BlockedBySafetyFilter:
                notices.post_refused_by_the_filter(
                    scene.job, "the scene's selected photos", "no starting picture was drawn"
                )
                raise Refused(SHOT_REFUSED) from None

    facing = (
        shot_side_after_draw.check(
            step,
            key,
            prompt,
            files,
            sent,
            purpose=SHOT_PURPOSE,
            group=group["group"],
            drawing_source=lambda number: _starting_photo(
                scene, number, clean=True, saved_cleanup_only=True
            )[0],
        )
        if tool.photo_preparation is not None
        else None
    )
    if facing is not None:
        key, prompt, sent = facing.file, facing.prompt, facing.photos
        source = sent[0]

    # A joined product's shot was drawn from a photo of each piece it shows.
    evidence = [source, *(photo for photo in sent if photo.piece)]
    drawing = key
    zoomed = pieces.redraw_small(scene, key, evidence, source=source)
    assert zoomed is not None
    key = zoomed.file

    def checked(picture: str) -> dict[str, Any]:
        return check(
            scene.job,
            picture,
            evidence,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="starting picture",
            drawn=True,
            redrawn_from=drawing,
        )

    redrawn = pieces.redraw_flagged(
        scene, key, checked(key), evidence, recheck=checked, colour=colour, source=source
    )
    sized = drawn_size.size_drawn(scene.job, redrawn.file)
    if owner_quote_verified and source.library_number is not None:
        owner_quote_note = side_check.OWNER_LINE.format(
            scene=scene.number, photo=source.library_number
        )
    told = tuple(
        filter(
            None,
            (
                not_laid,
                owner_quote_note,
                redrawn.line,
                sized.line if sized else "",
                STARTED_FROM_CUSTOMER_PHOTO.format(scene=scene.number, photo=source.library_number)
                if source.customer_photo
                else STARTED_FROM_PHOTO.format(number=source.library_number),
                *(
                    preparation.lines(scene.number)
                    if preparation is not None and (facing is None or not facing.record.kept)
                    else ()
                ),
                facing.record.line(scene.number) if facing is not None else "",
            ),
        )
    )
    return keep_picture(
        call,
        sized.file if sized else redrawn.file,
        prompt=prompt,
        window=window,
        ruling=redrawn.ruling,
        photos=sent,
        colour=colour,
        form={
            "description": tool.description,
            "wide": {
                "group": group["group"],
                "index": tool.index,
                "redo_change": tool.change or None,
            },
            "start_from": source.library_number,
            "small_zoom": zoomed.record,
            **(
                {"side_after_draw": facing.record.model_dump(mode="json")}
                if facing is not None
                else {}
            ),
            **(
                {"source_preparation": preparation.model_dump(mode="json")}
                if preparation is not None
                else {}
            ),
            **({REPLACEMENT_PHOTO: True} if tool.replacement_photo is not None else {}),
            **({"body_size": sized.record} if sized else {}),
        },
        step=step,
        previous_picture=current_picture(call),
        code_changes=told,
        product_redraw=redrawn.record,
        chosen_shop_photo=(
            source.library_number
            if (facing is not None and facing.record.kept)
            or (preparation is not None and preparation.swapped)
            else None
        ),
    )


def draw_shot(step: SceneStep) -> ProducedItem:
    """Keep the planned photo or draw and check the shot from its one source."""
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
            step, tool.around_photo, words, named, ignored, match_cast=True
        )
        if isinstance(made, ProducedItem):
            return made
        not_laid = made
    if not tool.no_drawing_limit and not call.model_calls.filter(purpose=SHOT_PURPOSE).exists():
        product_flags.refuse_another_drawing(call, scene, product_flags.drawing_limit(scene))
    colour = cut_and_send.planned_colour(scene)
    previous = (
        call.model_calls.filter(
            purpose=SHOT_PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="file"
        )
        .exclude(shot_side_after_draw.REDRAW_REQUEST)
        .order_by("created_at", "pk")
        .first()
    )
    # A paid draw from before one-photo shots still finishes its saved request.
    if previous is None or "selected_photos" in previous.handoff.get("details", {}):
        return _draw_one_photo(step, tool, previous, not_laid)
    start = None
    if (number := previous.handoff.get("details", {}).get("start_from")) is not None:
        file = previous.handoff["pictures"][0]
        start = SelectedPhoto(
            file=file, line=START_PHOTO_LINE, library_number=number, original_file=file
        )
    start_from = start.library_number if start is not None else None
    sent, photos = _legacy_refs(scene, previous)
    assert isinstance(previous.output, dict)
    bare_key = str(previous.output["file"])
    prompt = str(previous.handoff["prompt"])
    key = bare_key
    if start is None and adds_on_product(on_product):
        look_prefix = product_look.DRAWING_LINE.split("{look}", 1)[0]
        look = next((line for line in prompt.splitlines() if line.startswith(look_prefix)), "")
        key, added = _add_on_product(step, scene, group, photos, bare_key, on_product, look)
        prompt = f"{prompt}\n\n{THEN_EDITED}\n{added}"

    def checked(picture: str) -> dict[str, Any]:
        return check(
            scene.job,
            picture,
            photos,
            scene_step=step,
            colour=colour,
            starting=scene,
            making="starting picture",
            drawn=True,
        )

    ruling = checked(key)
    redrawn = (
        product_redraw.Redrawn(key, ruling)
        if start is not None
        else product_redraw.on_product_flag(
            scene.job, key, ruling, recheck=checked, colour=colour or "", scene=scene.number
        )
    )
    # A shot drawn next to a person is brought to the product's true size (spec #1640 part 5.8).
    sized = drawn_size.size_drawn(scene.job, redrawn.file) if start is None else None
    told = [line for line in (not_laid, redrawn.line) if line]
    if sized is not None and sized.line:
        told.append(sized.line)
    if start_from is not None:
        told.append(STARTED_FROM_PHOTO.format(number=start_from))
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
        },
        step=step,
        previous_picture=current_picture(call),
        code_changes=tuple(told),
        product_redraw=redrawn.record,
    )


def _legacy_refs(
    scene: Scene, previous: ModelCall
) -> tuple[list[SelectedPhoto], list[SelectedPhoto]]:
    """Recover the references the paid legacy request actually used, in their saved order."""
    library = library_of(scene.job)
    by_file = {item.file: item for item in library}
    by_number = {item.number: item for item in library}
    start_from = previous.handoff.get("details", {}).get("start_from")
    prompt = str(previous.handoff["prompt"])
    headings, _, _ = prompt.partition(
        "\nDraw this one shot as one complete, sharp vertical phone photo."
    )
    labels = {
        int(match[1]): match[2]
        for match in re.finditer(r"^Image (\d+): (.+)$", headings, flags=re.MULTILINE)
    }
    sent: list[SelectedPhoto] = []
    products: list[SelectedPhoto] = []
    for index, file in enumerate(previous.handoff["pictures"], 1):
        label = labels.get(index, "")
        if not label or label.startswith(
            (product_guides.SHAPE_LINE, "an earlier shot of this same ad.")
        ):
            continue
        item = by_file.get(file)
        if item is not None and isinstance(item.source, TrueCrop):
            item = by_number.get(item.source.of)
        photo = SelectedPhoto(
            file=file,
            line=f"Image {index}: {label}",
            library_number=start_from
            if index == 1 and start_from is not None
            else (item.number if item is not None else None),
            original_file=item.file if item is not None else None,
        )
        sent.append(photo)
        if label.startswith("The ad's product, a real photo of it"):
            products.append(photo)
    return sent, products


def match_line(job: Job, *, joined: bool) -> str:
    """What a later shot takes from the first shot's picture."""
    if light_per_shot(job):
        return JOINED_MATCH_OWN_LIGHT if joined else ONE_PHOTO_MATCH_OWN_LIGHT
    return JOINED_MATCH if joined else ONE_PHOTO_MATCH


def scene_line(job: Job, *, joined: bool) -> str:
    """Where a shot's person, place and light come from."""
    if light_per_shot(job):
        return JOINED_SCENE_OWN_LIGHT if joined else ONE_PHOTO_SCENE_OWN_LIGHT
    return JOINED_SCENE if joined else ONE_PHOTO_SCENE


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
    look: str,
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
                look,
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
