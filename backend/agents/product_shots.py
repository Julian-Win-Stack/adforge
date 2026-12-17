"""draw_product_shots: an ad's product shots, each drawn alone at full size from the shop's real
photos, the cast pictures and the Producer's words, with the product bare and whole first, then,
when the shot's on_product names something, what touches, holds or lies on it added in a second
picture edit that keeps the product as drawn (ADR 0037). No wide guide picture is drawn.

Each shot is code's own call (`SHOT_TOOL`, agent `PRODUCT_SHOT_AGENT`) with a starting-picture
step of its scene, so it is checked, kept and given to the Producer as any drawn picture is; the
call itself never enters the Producer's conversation, which holds only its one draw_product_shots
call.

Without a wide picture, what the words leave open (the table, loose props, the light) would
drift from shot to shot, so every later shot of a call also sends the first shot's final picture
to match those only, waiting for it while it is drawn (spec #1688 part 16.7)."""

import re
from time import monotonic, sleep
from typing import Any, Literal

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field

from chat import picture_progress
from gateway.gateway import EDIT_SIZE, edit_picture
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import (
    as_the_product,
    cut_and_send,
    drawn_size,
    library_items,
    notices,
    product_guides,
    product_look,
    step_lines,
)
from jobs.models import ProducedItem, Scene, SceneStep
from jobs.picture_rules import PICTURE_FIX_FACTS
from jobs.scene_look import with_ad_look

from . import one_agent_changes, one_agent_scenes, proto_fault
from .loop import Refused
from .models import PRODUCT_SHOT_AGENT, ToolCall
from .producer_common import AdTool
from .scene_agent import lifecycle, page_views, product_redraw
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
    'wool on its pins, a lid on it; or "nothing". The picture model redraws a product wrong '
    "when something covers it or holds it as it is first drawn, so code draws the shot with "
    "the product bare and whole first, as the description says, and then adds this in a "
    "second step that keeps the product as drawn."
)
DESCRIPTION_BOX = (
    "This shot's own picture with the product bare and whole: framing, pose, where the product "
    "is and how big it is in the frame, with hands and people clear of it. What touches, holds "
    "or lies on it goes in on_product. Not what the product looks like."
)
BLANK_ON_PRODUCT = (
    "Scene {scene}'s on_product is empty. Write what touches, holds or lies on the product "
    "in this shot, or nothing."
)
BARE_LINE = (
    "The product is bare and whole in this picture: nothing lies on it, no hand touches or "
    "holds it, and every part of it is in clear view."
)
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
MATCH_LOOK_SECONDS = 3
MATCH_WAIT_SECONDS = 420
PIECE_PHOTO_LINE = "{line} It is the piece in library photo {number}."
PIECE_LINE = " This {what} shows the piece in library photo {number}."

TOLD = (
    "Draw an ad's product shots, the shots whose starting picture shows the product, in one "
    "call. Code draws each shot alone at full size from the shop's real product photos, the "
    "cast pictures and your words, in two steps: first with the product bare and whole, as "
    "each shot's description says, then, when on_product names something, it adds what "
    "touches, holds or lies on the product to that picture, keeping the product as drawn. "
    "The picture model redraws a product wrong when something covers it or a hand holds it "
    "as it is first drawn, and when it copies a small drawn copy of it, so no wide guide "
    "picture is sent. People, clothes, room and light stay matched from shot to shot through "
    "people_place_light, written once for all the shots, and the cast pictures. Each "
    "full-size picture is checked and arrives like a drawn picture, ready to film. Shots in "
    "different places can be listed together, each with its place in its own description. A "
    "shot that does not show the product is drawn with draw_scene_picture. A bad shot is "
    "redone alone with redo in place of shots: code draws only that shot again, with your "
    "change; the other shots stay as they are. "
    f"{one_agent_scenes.MATCH_FACT} {one_agent_scenes.LOOK_FACT}"
)
STARTED = (
    "Started scenes {scenes}. Each starting picture is drawn alone at full size from the real "
    "photos with the product bare, then what touches it is added, checked, and arrives on its "
    "own."
)


# PROTOTYPE product-fault fix, change 2.
PHOTO_THIS_WAY_SHOT = (
    "Leave null to keep the plan's photo_this_way for this scene. A library number here "
    "replaces it: the photo that shows the product the way this shot does (used, worn, held, "
    "open, next to a person or thing), which this shot's picture is then drawn starting from."
)
SAME_PICTURE_REASON_DRAW = (
    "Only when you draw for an owner's change starting from the same photo this scene's "
    "newest picture was drawn starting from: why will the same picture give a different "
    "result? Any reason is taken as written. Blank otherwise."
)
DRAW_SAME_PHOTO = (
    "Scene {scene} was already drawn starting from library photo {photo}. "
    + PICTURE_FIX_FACTS
    + " To draw from the same photo anyway, fill same_picture_reason: why will the same "
    "picture give a different result? Nothing was drawn and no try was used."
)
STARTS_FROM = "Scene {scene}'s picture is drawn starting from library photo {photo}."
UNKNOWN_START = (
    "Code ignored photo_this_way {photo} for scene {scene}: it is not in the ad's library."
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
    drawn_because: str = Field(default="", description=one_agent_scenes.DRAWN_BECAUSE_BOX)
    photo_this_way: int | None = Field(default=None, description=PHOTO_THIS_WAY_SHOT)
    same_picture_reason: str = Field(default="", description=SAME_PICTURE_REASON_DRAW)


class Redo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    change: str = Field(description="What to change in this shot.")
    drawn_because: str = Field(default="", description=one_agent_scenes.DRAWN_BECAUSE_BOX)
    photo_this_way: int | None = Field(default=None, description=PHOTO_THIS_WAY_SHOT)
    same_picture_reason: str = Field(default="", description=SAME_PICTURE_REASON_DRAW)


class DrawProductShots(AdTool):
    __doc__ = TOLD

    name = "draw_product_shots"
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

    def run(self, call: ToolCall) -> str:
        if bool(self.shots) == bool(self.redo):
            raise Refused(EITHER)
        named = self.shots or self.redo
        scenes = [each.scene for each in named]
        if len(set(scenes)) != len(scenes):
            raise Refused(NAMED_TWICE)
        changes: list[str] = []
        with transaction.atomic():
            # Run again after a restart, the shots this call already started stand as they are.
            if ToolCall.objects.filter(
                session=call.session, call_id__startswith=f"{call.call_id}~"
            ).exists():
                return call.result
            starts: dict[int, int | None] = {}
            for each in named:
                locked = one_agent_scenes.locked_scene(
                    call, each.scene, ad=self.ad, needs_clip=False
                )
                one_agent_scenes.refuse_unexplained_draw(locked, each.drawn_because)
                one_agent_changes.refuse_until_look_checked(locked)
                starts[each.scene] = _start_photo(call, locked, each, changes)
            changes.extend(
                STARTS_FROM.format(scene=scene, photo=photo)
                for scene, photo in starts.items()
                if photo is not None
            )
            if self.shots:
                groups = self._groups(call, changes)
            else:
                groups = self._redone(call)
            for group, wanted in groups:
                for index, each in enumerate(group["shots"]):
                    if each["scene"] in wanted:
                        _start_shot(
                            call,
                            self.ad,
                            group,
                            index,
                            wanted[each["scene"]],
                            start_from=starts.get(each["scene"]),
                        )
            started = ", ".join(map(str, scenes))
            call.result = " ".join(
                [
                    STARTED.format(scenes=started),
                    *changes,
                ]
            )
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result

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
            dumped = each.model_dump(exclude_none=True)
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


class ShotPicture(one_agent_scenes.DrawScenePicture):
    """Code's own call for one shot of a draw_product_shots; the Producer never calls it."""

    name = SHOT_TOOL
    product_photo: int | None = None
    # The shot's group: its name, every shot of it with its on_product, the people, place and
    # light and the cast picks. Named `wide` because saved calls carry that name.
    wide: dict[str, Any]
    index: int
    change: str = ""
    # PROTOTYPE change 2: the library photo this shot's picture is drawn starting from.
    start_from: int | None = None


def _start_photo(call: ToolCall, scene: Scene, each: Shot | Redo, changes: list[str]) -> int | None:
    """PROTOTYPE change 2 and 4c: the photo this shot starts from (the box here, else the
    plan's photo_this_way), saved on the scene. For an owner's change, refused with the
    same-picture question when the scene's newest picture was drawn starting from the same
    photo and no reason is given."""
    every = {item.number for item in library_items.originals(scene.job)}
    if each.photo_this_way is not None:
        if each.photo_this_way not in every:
            changes.append(UNKNOWN_START.format(photo=each.photo_this_way, scene=scene.number))
        elif scene.photo_this_way != str(each.photo_this_way):
            Scene.objects.filter(pk=scene.pk).update(photo_this_way=str(each.photo_this_way))
            scene.photo_this_way = str(each.photo_this_way)
    photo = int(scene.photo_this_way) if scene.photo_this_way.isdigit() else None
    if photo is None or photo not in every:
        return None
    if each.same_picture_reason.strip() or proto_fault.saved_before_boxes(call):
        return photo
    newest = (
        scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        .exclude(file="")
        .order_by("-created_at", "-pk")
        .first()
    )
    drawn_from = ((newest.sent or {}).get("form") or {}).get("start_from") if newest else None
    if drawn_from == photo and _for_owners_change(call, scene):
        raise Refused(DRAW_SAME_PHOTO.format(scene=scene.number, photo=photo))
    return photo


def _for_owners_change(call: ToolCall, scene: Scene) -> bool:
    """A try for an owner's change: the ad was already shown to the owner, or the scene's
    work carries a filed change. While an ad is first being made, this is False."""
    from . import asked_changes
    from .producer_versions import _last_shown_file

    if _last_shown_file(call.session, scene.job) is not None:
        return True
    run = one_agent_scenes.open_run(scene)
    if run is not None and run.asked_filing_id is not None:
        return True
    try:
        filing = one_agent_changes.pending_filing(scene, run, asked_changes.owner_message_for(call))
    except Refused:
        return False
    return filing is not None


def _start_shot(
    call: ToolCall,
    ad: int | None,
    group: dict[str, Any],
    index: int,
    change: str,
    *,
    start_from: int | None = None,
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
        **({"change": change} if change else {}),
        **({"start_from": start_from} if start_from is not None else {}),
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
    scene = one_agent_scenes.locked_scene(child, tool.scene, ad=ad, needs_clip=False)
    child.job = scene.job
    child.save(update_fields=["job"])
    one_agent_scenes.require_idle_scene(scene)
    run, filing = one_agent_scenes.run_for_making(child, scene)
    if run is not None and run.starting_pictures >= run.starting_picture_limit:
        raise Refused(f"Scene {scene.number}: {lifecycle.picture_tries_used_up(run, 'starting')}")
    tool.references(scene)
    one_agent_scenes.start_making_step(
        child,
        scene,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        run=run,
        note=change or tool.description,
        filing=filing,
    )
    child.result = f"Started scene {scene.number}'s product shot."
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


def _product_photos(
    scene: Scene, tool: ShotPicture, pieces: list[int]
) -> tuple[list[SelectedPhoto], list[str]]:
    """The real photos sent as the product, as draw_scene_picture sends them, after each named
    piece's real photo in `pieces` (for a set of different-looking pieces)."""
    picks, _, changes = tool.references(scene)
    originals = {item.number: item for item in as_the_product.real_photos(scene.job)}
    every = {item.number: item for item in library_items.originals(scene.job)}
    named = [number for number in dict.fromkeys(pieces) if number in originals]
    chosen = [
        (originals[number], PIECE_PHOTO_LINE.format(line=as_the_product.LINE, number=number))
        for number in named
    ] + [
        (every[pick.item], pick.take)
        for pick in picks
        if pick.as_product and pick.item not in named
    ]
    photos = []
    for number, (item, line) in enumerate(chosen, 1):
        sent = as_the_product.sent_as(scene.job, item)
        photos.append(
            SelectedPhoto(
                file=sent.file,
                line=f"Image {number}: {line}",
                library_number=item.number,
                original_file=item.file,
            )
        )
    return photos, [change for change in changes if change.startswith(as_the_product.CHANGES)]


def _scene_photos(scene: Scene, tool: ShotPicture, first: int) -> list[SelectedPhoto]:
    """The scene's other picks a drawing sends, as draw_scene_picture sends them: the owner's
    photos for this scene and the owner part's picture."""
    picks, _, _ = tool.references(scene)
    every = {item.number: item for item in library_items.originals(scene.job)}
    others = [pick for pick in picks if not pick.as_product]
    return [
        SelectedPhoto(
            file=swapped(scene, list(every.values()), every[pick.item]).file,
            line=f"Image {first + number}: {pick.take}",
            library_number=pick.item,
            original_file=every[pick.item].file,
        )
        for number, pick in enumerate(others)
    ]


def _cast(scene: Scene, tool: ShotPicture, first: int) -> list[SelectedPhoto]:
    _, carried, _ = tool.references(scene)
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
    """One shot's starting picture, at full size, from the real photos and the cast pictures,
    plus the look line, with the product bare and whole (call 1); then, when the shot's
    on_product names something, that added in a picture edit that keeps the product as drawn
    (call 2). The final picture is checked and kept as a drawn picture is."""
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
    tool.references(scene)
    one_agent_scenes.prepare_owner_part(scene)
    photos, changes = _product_photos(
        scene, tool, [tool.product_photo] if tool.product_photo else []
    )
    colour = cut_and_send.planned_colour(scene)
    previous = (
        call.model_calls.filter(
            purpose=SHOT_PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED, output__has_key="file"
        )
        .order_by("created_at", "pk")
        .first()
    )
    # PROTOTYPE change 2: a shot that names a photo showing the product this way is drawn
    # starting from it: image 1, the product photos after it for the colour; one step.
    start = _start_picture(scene, tool)
    if start is not None:
        photos = [_shifted(photo) for photo in photos]
    lead = 1 if start is not None else 0
    others = _scene_photos(scene, tool, len(photos) + 1 + lead)
    first_cast = len(photos) + len(others) + 1 + lead
    if first_cast - 1 + len(_cast(scene, tool, 0)) > page_views.MOST_PICTURES:
        raise Refused(
            f"The picture model takes at most {page_views.MOST_PICTURES} reference photos, "
            "including the product photos, cast portraits and place."
        )
    cast = _cast(scene, tool, first_cast)
    if previous is not None and isinstance(previous.output, dict):
        bare_key = str(previous.output["file"])
        prompt = str(previous.handoff["prompt"])
    else:
        if _filter_refused(call, SHOT_PURPOSE):
            raise Refused(SHOT_REFUSED)
        if step.prompt:
            raise DrawRequestInterrupted
        # The look line first: writing it also reads the product's size, which decides below
        # whether the product is tiny (on main the wide picture wrote it before any shot).
        look = product_look.drawing_line(scene.job)
        sent_first = [start] if start is not None else []
        files = [photo.file for photo in [*sent_first, *photos, *others, *cast]]
        lines = [photo.line for photo in [*sent_first, *photos, *others, *cast]]
        # A tiny product's enlarged real main part goes last, for its shape (#1625).
        guides = product_guides.for_drawing(
            scene.job, (photo.library_number for photo in photos), len(files)
        )
        lines.extend(product_guides.lines(guides, len(files) + 1))
        files.extend(guide.file for guide in guides)
        # A later shot matches the first shot's table, props and light; left out, never
        # refused, when the picture model's reference limit is already reached.
        if tool.index and len(files) < page_views.MOST_PICTURES:
            match = _first_shot_picture(call, group)
            if match is not None:
                files.append(match)
                lines.append(MATCH_LINE.format(number=len(files)))
        description, *rest = _shot_lines(each)
        prompt = with_ad_look(
            scene.job,
            "\n".join(
                part
                for part in [
                    *lines,
                    "Draw this one shot as one complete, sharp vertical phone photo.",
                    f"People, place and light: {group['people_place_light']}",
                    f"This shot: {description}",
                    *(
                        [
                            proto_fault.START_KEEP_ONLY,
                            proto_fault.ON_PRODUCT_LINE.format(on_product=on_product)
                            if adds_on_product(on_product)
                            else "",
                        ]
                        if start is not None
                        else [BARE_LINE]
                    ),
                    *rest,
                    f"Product setting: {scene.product_setting}" if scene.product_setting else "",
                    f"Shot distance: {scene.distance}." if scene.distance else "",
                    REDO_CHANGE_LINE.format(change=tool.change) if tool.change else "",
                    look,
                    PRODUCT_DESIGN_LINE,
                ]
                if part
            ),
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
                    details={"group": group["group"], "scene": scene.number},
                )
            except BlockedBySafetyFilter:
                notices.post_refused_by_the_filter(
                    scene.job, "the scene's selected photos", "no starting picture was drawn"
                )
                raise Refused(SHOT_REFUSED) from None
    key = bare_key
    if start is None and adds_on_product(on_product):
        key, added = _add_on_product(step, scene, group, photos, bare_key, on_product)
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

    redrawn = product_redraw.on_product_flag(
        scene.job, key, checked(key), recheck=checked, colour=colour or "", scene=scene.number
    )
    # A shot drawn next to a person is brought to the product's true size (spec #1640 part 5.8).
    sized = drawn_size.size_drawn(scene.job, redrawn.file) if start is None else None
    told = [redrawn.line] if redrawn.line else []
    if start is not None:
        told.insert(0, f"This shot was drawn starting from library photo {start.library_number}.")
    if sized is not None and sized.line:
        told.append(sized.line)
    return keep_picture(
        call,
        sized.file if sized is not None else redrawn.file,
        prompt=prompt,
        window=window,
        ruling=redrawn.ruling,
        # The bare picture and the tiny-product guides are never among the sent photos: a
        # sent picture with no library number reads as a drawn place, and filming would then
        # call the starting picture out of date (jobs.scene_pictures.matches).
        photos=[*([start] if start is not None else []), *photos, *others, *cast],
        colour=colour,
        form={
            **({"start_from": start.library_number} if start is not None else {}),
            "description": tool.description,
            "wide": {
                "group": group["group"],
                "index": tool.index,
                "redo_change": tool.change or None,
            },
            "bare_first": {"bare_key": bare_key, "on_product": on_product},
            **({"body_size": sized.record} if sized is not None else {}),
        },
        step=step,
        previous_picture=current_picture(call),
        code_changes=(*changes, *told),
        product_redraw=redrawn.record,
    )


def _start_picture(scene: Scene, tool: ShotPicture) -> SelectedPhoto | None:
    """PROTOTYPE change 2: the library photo the shot starts from, as image 1."""
    if tool.start_from is None:
        return None
    item = {each.number: each for each in library_items.originals(scene.job)}.get(tool.start_from)
    if item is None:
        return None
    return SelectedPhoto(
        file=item.file,
        line=proto_fault.START_LINE,
        library_number=item.number,
        original_file=item.file,
    )


def _shifted(photo: SelectedPhoto) -> SelectedPhoto:
    """The photo's line with its image number one later, after the start photo."""
    line = re.sub(r"^Image (\d+):", lambda found: f"Image {int(found[1]) + 1}:", photo.line)
    return photo.model_copy(update={"line": line})


def _first_shot_picture(call: ToolCall, group: dict[str, Any]) -> str | None:
    """The final picture of the group's first shot (call 2's when its on_product names
    something, else call 1's): the newest succeeded one, so a redo of a later shot takes the
    first shot's newest picture and does not wait for a redo of it still running. While it is
    drawn, looked for every MATCH_LOOK_SECONDS; None once its draw step ended without a picture
    or MATCH_WAIT_SECONDS are up."""
    first = group["shots"][0]
    purpose = ADD_PURPOSE if adds_on_product(str(first.get("on_product") or "")) else SHOT_PURPOSE
    # Narrowed to this ad's calls (an indexed key) before the details are read, every look.
    of_the_first = {
        "job": call.job_id,
        "handoff__details__group": group["group"],
        "handoff__details__scene": first["scene"],
    }
    deadline = monotonic() + MATCH_WAIT_SECONDS
    while True:
        found = (
            ModelCall.objects.filter(
                purpose=purpose,
                outcome=ModelCall.Outcome.SUCCEEDED,
                output__has_key="file",
                **of_the_first,
            )
            .order_by("-created_at", "-pk")
            .first()
        )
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
