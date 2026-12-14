"""draw_product_shots: an ad's product shots, first drawn together in one wide picture as a
guide that keeps the people, clothes, room and light the same, then each drawn alone at full
size from the shop's real photo first and its panel second, plus the look line (ADR 0031).

The wide picture is never filmed, checked, cut into a starting picture or put in the library:
a panel enlarged to the frame is soft. Each shot is code's own call (`SHOT_TOOL`, agent
`PRODUCT_SHOT_AGENT`) with a starting-picture step of its scene, so it is checked, kept and
given to the Producer as any drawn picture is; the call itself never enters the Producer's
conversation, which holds only its one draw_product_shots call."""

import io
import time
from typing import Any, Literal

import PIL.Image
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field

from adforge import file_store
from chat import picture_progress
from gateway.gateway import EDIT_SIZE, edit_picture
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import (
    as_the_product,
    cut_and_send,
    drawn_size,
    job_locks,
    library_items,
    notices,
    product_guides,
    product_look,
    step_lines,
)
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.scene_look import with_ad_look

from . import one_agent_changes, one_agent_scenes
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

WIDE_PURPOSE = "draw_product_shots"
SHOT_PURPOSE = "draw_product_shot"
# Prototype bare-first: the second call, what touches or lies on the product added.
ADD_PURPOSE = "draw_product_shot_add"
SHOT_TOOL = one_agent_scenes.PRODUCT_SHOT_TOOL
# Shots in one wide picture: four is the most whose panels keep a usable size.
MOST_PANELS = 4
# The share of a panel's width trimmed off each side, for the dividing white line.
TRIM = 0.012

SHOT_REFUSED = "The picture model's safety filter refused these photos or this picture."
WIDE_REFUSED = "The picture model's safety filter refused the wide picture of these shots."
EITHER = "Give either shots (draw new product shots) or redo (shots to draw again), not both."
NAMED_TWICE = "Name each scene once."
BLANK_PEOPLE = (
    "people_place_light is empty. It holds the people, the place and the light, written once "
    "for all the shots."
)
NO_WIDE = (
    "No one earlier wide picture of draw_product_shots holds scenes {scenes}. Redo only "
    "scenes drawn together, or draw them again with shots."
)
NOT_DRAWN = "The wide picture of scenes {scenes} isn't drawn yet. Wait for their starting pictures."
PANEL_LINE = (
    "Image {number}: the guide for this shot, cut from a wide picture of this ad's shots. Keep "
    "its people, clothes, room, light, framing and pose, and draw the shot again as one "
    "complete, sharp photo. The product's look comes from the real photos and the written "
    "look, not from this guide."
)
GUIDE_LINE = (
    "Image {number} is an earlier wide picture of this ad's shots: keep the same people, the "
    "same place, the same light and the same product as in it."
)
CHANGE_LINE = (
    "Change from the guide: {change} Where this change differs from the guide, the change wins."
)
ON_PRODUCT_BOX = (
    "What touches, holds or lies on the product in this shot: a hand holding it, food on it, "
    'wool on its pins, a lid on it; or "nothing". The picture model redraws a product wrong '
    "when something covers it or holds it as it is first drawn, so code draws the shot with "
    "the product bare and whole first, as the description says, and then adds this in a "
    "second step that keeps the product as drawn."
)
BLANK_ON_PRODUCT = (
    "Scene {scene}'s on_product is empty. Write what touches, holds or lies on the product "
    "in this shot, or nothing."
)
BARE_LINE = (
    "The product is bare and whole in this picture: nothing lies on it, no hand touches or "
    "holds it, and every part of it is in clear view."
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
ADD_PANEL_LINE = (
    "Image {number}: a rough earlier sketch of this ad's shot, for the people, their faces, "
    "hair and clothes, the room and the light only: make those in image 1 match it. Its "
    "product is a rough sketch and wrong: take nothing of the product from it."
)
EARLIER_NOT_PRODUCT = (
    "Take nothing of the product from this picture: the product comes from the shop's real "
    "photos and the written look."
)
MATCH_LINE = (
    "Image {number}: an earlier shot of this same ad. Match its table, background props, "
    "cloth, loose things and light only. The product comes from the shop's real photos and "
    "the written look, not from this picture."
)
# How long a later shot waits for the first shot's final picture, and how often it looks.
MATCH_WAIT_SECONDS = 420
MATCH_LOOK_SECONDS = 3
NOTHING_ON = {"", "nothing", "none", "no", "n/a", "nothing touches it", "nothing on it"}
PIECE_PHOTO_LINE = "{line} It is the piece in library photo {number}."
PIECE_LINE = " This {what} shows the piece in library photo {number}."

OLD_TOLD = (
    "Draw an ad's product shots, the shots whose starting picture shows the product, in one "
    "call. Code first draws them together in one wide picture, side by side, each in its own "
    "tall panel: a guide that keeps the people, clothes, room and light the same from shot to "
    "shot. Code then draws each shot alone at full size from the shop's real product photo "
    "first and that shot's panel second, plus the look line, because a panel filmed as it is "
    "comes out soft. Each full-size picture is checked and arrives like a drawn picture, "
    "ready to film. Two to four shots share one wide picture; with five or more the rest go "
    "in a second wide picture that gets the first as its guide. Shots in different places can "
    "be listed together, each with its place in its own description. A shot that does not "
    "show the product is drawn with draw_scene_picture. A bad shot is redone alone with redo "
    "in place of shots: code draws only that shot again at full size from its same panel, "
    "with your change; the wide picture and the other shots stay as they are. "
    f"{one_agent_scenes.MATCH_FACT} {one_agent_scenes.LOOK_FACT}"
)
BARE_TOLD = (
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
TOLD = BARE_TOLD if settings.BARE_FIRST else OLD_TOLD


class Shot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    description: str = Field(
        description="This shot's own picture with the product bare and whole: framing, pose, "
        "where the product is and how big it is in the frame, with hands and people clear of "
        "it. What touches, holds or lies on it goes in on_product. Not what the product "
        "looks like."
    )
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


class Redo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    change: str = Field(description="What to change in this shot.")
    drawn_because: str = Field(default="", description=one_agent_scenes.DRAWN_BECAUSE_BOX)


class DrawProductShots(AdTool):
    __doc__ = TOLD

    name = WIDE_PURPOSE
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
            for each in named:
                locked = one_agent_scenes.locked_scene(
                    call, each.scene, ad=self.ad, needs_clip=False
                )
                one_agent_scenes.refuse_unexplained_draw(locked, each.drawn_because)
                one_agent_changes.refuse_until_look_checked(locked)
            if self.shots:
                groups = self._groups(call, changes)
            else:
                groups = self._redone(call)
            for group, wanted in groups:
                for index, each in enumerate(group["shots"]):
                    if each["scene"] in wanted:
                        _start_shot(call, self.ad, group, index, wanted[each["scene"]])
            started = ", ".join(map(str, scenes))
            call.result = " ".join(
                [
                    f"Started scenes {started}. Each starting picture is drawn alone at full "
                    "size from the real photos with the product bare, then what touches it is "
                    "added, checked, and arrives on its own."
                    if settings.BARE_FIRST
                    else f"Started scenes {started}. Each starting picture is drawn alone at "
                    "full size from the real photo and its panel of the wide guide picture, "
                    "checked, and arrives on its own.",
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
            if settings.BARE_FIRST and not each.on_product.strip():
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
        cast = [pick.model_dump() for pick in self.picks]
        groups: list[dict[str, Any]] = []
        for number, start in enumerate(range(0, len(shots), MOST_PANELS)):
            group: dict[str, Any] = {
                "group": f"{call.pk}-{number}",
                "people_place_light": self.people_place_light.strip(),
                "cast": cast,
                "shots": shots[start : start + MOST_PANELS],
            }
            if number:
                group["guide"] = {key: groups[0][key] for key in groups[0] if key != "guide"}
            groups.append(group)
        return [(group, {each["scene"]: "" for each in group["shots"]}) for group in groups]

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
        if not wide_ready(group["group"]):
            raise Refused(NOT_DRAWN.format(scenes=named))
        return [(group, wanted)]


class ShotPicture(one_agent_scenes.DrawScenePicture):
    """Code's own call for one shot of a draw_product_shots; the Producer never calls it."""

    name = SHOT_TOOL
    product_photo: int | None = None
    # The shot's group: its wide picture's key name, every shot of it, the people, place and
    # light, the cast picks and, for a second group, the first group as its guide.
    wide: dict[str, Any]
    index: int
    change: str = ""


def _start_shot(
    call: ToolCall, ad: int | None, group: dict[str, Any], index: int, change: str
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


def wide_size(count: int) -> str:
    """Panels of 1152x2048 side by side while the longest edge stays at most 3840 (the
    picture model's limit); four panels are 960x1712."""
    if count <= 3:
        return f"{1152 * count}x2048"
    return "3840x1712"


def drawn_wide(group: str) -> str | None:
    """The key of group `group`'s wide picture, once drawn."""
    found = (
        ModelCall.objects.filter(
            purpose=WIDE_PURPOSE,
            outcome=ModelCall.Outcome.SUCCEEDED,
            handoff__details__group=group,
            output__has_key="file",
        )
        .order_by("created_at", "pk")
        .first()
    )
    if found is None or not isinstance(found.output, dict):
        return None
    return str(found.output["file"])


def uses_wide() -> bool:
    """Whether product shots are drawn with a wide guide picture at all."""
    return not settings.BARE_FIRST or settings.BARE_FIRST_PANEL


def wide_ready(group: str) -> bool:
    """Whether a redo of group `group` can start: its wide picture is drawn, or none is used."""
    return not uses_wide() or drawn_wide(group) is not None


def adds_on_product(on_product: str) -> bool:
    """Whether a shot's on_product names something to add to its bare picture."""
    return on_product.strip().lower().rstrip(".") not in NOTHING_ON


def cut_panel(wide_key: str, count: int, index: int) -> str:
    """Panel `index` of a wide picture of `count` panels, the dividing line trimmed off and
    not enlarged."""
    with PIL.Image.open(io.BytesIO(file_store.read(wide_key))) as wide:
        picture = wide.convert("RGB")
    width, height = picture.size
    step = width / count
    trim = step * TRIM
    panel = picture.crop((round(step * index + trim), 0, round(step * (index + 1) - trim), height))
    out = io.BytesIO()
    panel.save(out, format="PNG")
    return file_store.save("product-shot-panel.png", out.getvalue())


def _kept_panel(group: str, scene: int) -> str | None:
    """The panel an earlier shot of `scene` in `group` was drawn from, so a redo draws from
    the very same one."""
    found = (
        ModelCall.objects.filter(
            purpose=SHOT_PURPOSE,
            outcome=ModelCall.Outcome.SUCCEEDED,
            handoff__details__group=group,
            handoff__details__scene=scene,
        )
        .order_by("created_at", "pk")
        .first()
    )
    return str(found.handoff["details"]["panel_key"]) if found is not None else None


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


def _shot_lines(each: dict[str, Any], what: str) -> list[str]:
    words = one_agent_scenes.listed_words(each.get("product_words"))
    piece = (
        PIECE_LINE.format(what=what, number=each["product_photo"])
        if each.get("product_photo")
        else ""
    )
    return [
        f"{each['description'].strip()}{piece}",
        f"Real size in this {what}: {each['real_size'].strip()}",
        f"{one_agent_scenes.PRODUCT_WORDS_LINE}\n{words}" if words else "",
    ]


def _group_tool(scene: Scene, group: dict[str, Any]) -> ShotPicture:
    each = group["shots"][0]
    return ShotPicture.model_validate(
        {
            "scene": scene.number,
            "real_size": each["real_size"],
            "product_words": each["product_words"],
            "description": each["description"],
            "picks": group["cast"],
            "wide": group,
            "index": 0,
        }
    )


def wide_picture(job: Job, group: dict[str, Any]) -> str:
    """Group `group`'s wide picture: drawn once, by whichever of its shots comes first; a
    second group's guide, the first group's wide picture, drawn first when it isn't yet."""
    with job_locks.one_at_a_time(job_locks.PRODUCT_SHOTS_LOCK, group["group"]):
        kept = drawn_wide(group["group"])
        if kept is not None:
            return kept
        # Refused once, the group's other shots are refused too, with no new request.
        if ModelCall.objects.filter(
            purpose=WIDE_PURPOSE,
            handoff__details__group=group["group"],
            error__startswith=f"{BlockedBySafetyFilter.__name__}:",
        ).exists():
            raise Refused(WIDE_REFUSED)
        guide = wide_picture(job, group["guide"]) if group.get("guide") else None
        scenes = {scene.number: scene for scene in job.scenes.all()}
        first = scenes[group["shots"][0]["scene"]]
        tool = _group_tool(first, group)
        pieces = [each["product_photo"] for each in group["shots"] if each.get("product_photo")]
        photos, _ = _product_photos(first, tool, [])
        if pieces:
            sent = {photo.library_number for photo in photos}
            more, _ = _product_photos(first, tool, [n for n in pieces if n not in sent])
            for photo in more:
                photos.append(
                    photo.model_copy(
                        update={"line": f"Image {len(photos) + 1}:{photo.line.split(':', 1)[1]}"}
                    )
                )
        cast: dict[str, SelectedPhoto] = {}
        for each in group["shots"]:
            for photo in _cast(scenes[each["scene"]], _group_tool(scenes[each["scene"]], group), 0):
                cast.setdefault(photo.file, photo)
        people = [
            photo.model_copy(
                update={"line": f"Image {len(photos) + number}:{photo.line.split(':', 1)[1]}"}
            )
            for number, photo in enumerate(cast.values(), 1)
        ]
        files = [photo.file for photo in [*photos, *people]]
        lines = [photo.line for photo in [*photos, *people]]
        if guide is not None:
            files.append(guide)
            lines.append(GUIDE_LINE.format(number=len(files)))
        count = len(group["shots"])
        panels = [
            "\n".join(
                part for part in [f"Panel {number} (from the left): " + first_line, *rest] if part
            )
            for number, (first_line, *rest) in (
                (number, _shot_lines(each, "panel"))
                for number, each in enumerate(group["shots"], 1)
            )
        ]
        prompt = "\n".join(
            part
            for part in [
                *lines,
                f"Make one wide image of {count} equal tall panels side by side, left to right, "
                "each a complete vertical phone photo of its own, with a thin white line between "
                "the panels. Every panel shows the same people, the same place, the same light "
                "and the same product.",
                f"People, place and light: {group['people_place_light']}",
                product_look.drawing_line(job),
                *panels,
                PRODUCT_DESIGN_LINE,
            ]
            if part
        )
        try:
            return edit_picture(
                job=job,
                purpose=WIDE_PURPOSE,
                prompt=with_ad_look(job, prompt),
                pictures=files,
                size=wide_size(count),
                details={
                    "group": group["group"],
                    "scenes": [each["scene"] for each in group["shots"]],
                },
            )
        except BlockedBySafetyFilter:
            notices.post_refused_by_the_filter(
                job, "the product shots' photos", "no wide picture was drawn"
            )
            raise Refused(WIDE_REFUSED) from None


def draw_shot(step: SceneStep) -> ProducedItem:
    """One shot's starting picture, at full size, from the real photos and the cast pictures,
    plus the look line; checked and kept as a drawn picture is. Bare-first (the prototype's
    default): drawn with the product bare and no panel, then what touches or lies on the
    product added in a second call. Otherwise from its panel of the group's wide picture."""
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
    bare = settings.BARE_FIRST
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
    # Bare-first sends no panel in the first call, so the other pictures move up one.
    panel_slot = 0 if bare else 1
    others = _scene_photos(scene, tool, len(photos) + 1 + panel_slot)
    first_cast = len(photos) + len(others) + 1 + panel_slot
    if first_cast - 1 + len(_cast(scene, tool, 0)) > page_views.MOST_PICTURES:
        raise Refused(
            f"The picture model takes at most {page_views.MOST_PICTURES} reference photos, "
            "including the product photos, this shot's panel, cast portraits and place."
        )
    if previous is not None and isinstance(previous.output, dict):
        key = str(previous.output["file"])
        prompt = str(previous.handoff["prompt"])
        wide_key = str(previous.handoff["details"]["wide_key"])
        panel_key = str(previous.handoff["details"]["panel_key"])
        cast = _cast(scene, tool, first_cast)
    else:
        if call.model_calls.filter(
            purpose=SHOT_PURPOSE, error__startswith=f"{BlockedBySafetyFilter.__name__}:"
        ).exists():
            raise Refused(SHOT_REFUSED)
        if step.prompt:
            raise DrawRequestInterrupted
        if uses_wide():
            wide_key = wide_picture(scene.job, group)
            panel_key = _kept_panel(group["group"], scene.number) or cut_panel(
                wide_key, len(group["shots"]), tool.index
            )
        else:
            wide_key = panel_key = ""
        cast = _cast(scene, tool, first_cast)
        files = [
            *(photo.file for photo in photos),
            *([] if bare else [panel_key]),
            *(photo.file for photo in [*others, *cast]),
        ]
        lines = [
            *(photo.line for photo in photos),
            *([] if bare else [PANEL_LINE.format(number=len(photos) + 1)]),
            *(photo.line for photo in [*others, *cast]),
        ]
        # A tiny product's enlarged real main part goes last, for its shape (#1625).
        guides = product_guides.for_drawing(
            scene.job, (photo.library_number for photo in photos), len(files)
        )
        lines.extend(product_guides.lines(guides, len(files) + 1))
        files.extend(guide.file for guide in guides)
        # Bare-first: a later shot takes the group's first shot's final picture for the
        # table, props and light, so what the words leave open matches from shot to shot.
        match = _first_shot_picture(group, scene.number) if bare else None
        if match is not None and len(files) < page_views.MOST_PICTURES:
            files.append(match)
            lines.append(MATCH_LINE.format(number=len(files)))
        description, *rest = _shot_lines(each, "shot")
        prompt = with_ad_look(
            scene.job,
            "\n".join(
                part
                for part in [
                    *lines,
                    "Draw this one shot as one complete, sharp vertical phone photo.",
                    f"People, place and light: {group['people_place_light']}",
                    f"This shot: {description}",
                    BARE_LINE if bare else "",
                    "" if bare or not on_product else f"On the product: {on_product}",
                    *rest,
                    f"Product setting: {scene.product_setting}" if scene.product_setting else "",
                    f"Shot distance: {scene.distance}." if scene.distance else "",
                    (
                        (
                            f"Change: {tool.change} Anything that touches or lies on the "
                            "product is added in a later step, not here."
                            if bare
                            else CHANGE_LINE.format(change=tool.change)
                        )
                        if tool.change
                        else ""
                    ),
                    product_look.drawing_line(scene.job),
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
                key = edit_picture(
                    job=scene.job,
                    purpose=SHOT_PURPOSE,
                    prompt=prompt,
                    pictures=files,
                    details={
                        "group": group["group"],
                        "scene": scene.number,
                        "panel_index": tool.index,
                        "panel_key": panel_key,
                        "wide_key": wide_key,
                        "bare": bare,
                    },
                )
            except BlockedBySafetyFilter:
                notices.post_refused_by_the_filter(
                    scene.job, "the scene's selected photos", "no starting picture was drawn"
                )
                raise Refused(SHOT_REFUSED) from None
    bare_key = key if bare else None
    if bare and adds_on_product(on_product):
        key, added_prompt = _add_on_product(step, scene, photos, key, panel_key, on_product)
        prompt = f"{prompt}\n\n--- then, as an edit of that picture ---\n{added_prompt}"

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
    sized = drawn_size.size_drawn(scene.job, redrawn.file)
    told = [redrawn.line] if redrawn.line else []
    if sized is not None and sized.line:
        told.append(sized.line)
    return keep_picture(
        call,
        sized.file if sized is not None else redrawn.file,
        prompt=prompt,
        window=window,
        ruling=redrawn.ruling,
        # The panel is kept in the form, never among the sent photos: a sent picture with no
        # library number reads as a drawn place, and filming would then call the starting
        # picture out of date (jobs.scene_pictures.matches).
        photos=[*photos, *others, *cast],
        colour=colour,
        form={
            "description": tool.description,
            "wide": {
                "key": wide_key,
                "group": group["group"],
                "panels": len(group["shots"]),
                "index": tool.index,
                "panel_key": panel_key,
                "redo_change": tool.change or None,
            },
            **({"bare_first": {"bare_key": bare_key, "on_product": on_product}} if bare else {}),
            **({"body_size": sized.record} if sized is not None else {}),
        },
        step=step,
        previous_picture=current_picture(call),
        code_changes=(*changes, *told),
        product_redraw=redrawn.record,
    )


def _add_on_product(
    step: SceneStep,
    scene: Scene,
    photos: list[SelectedPhoto],
    bare_key: str,
    panel_key: str,
    on_product: str,
) -> tuple[str, str]:
    """The second bare-first call: what touches or lies on the product added to the bare
    picture `bare_key`, the product kept as drawn. A run picked up after a restart keeps the
    added picture it already has."""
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
    shown = photos[:2]
    files = [bare_key, *(photo.file for photo in shown)]
    lines = [ADD_PHOTO_LINE.format(number=number) for number in range(2, len(files) + 1)]
    if settings.BARE_FIRST_PANEL and panel_key:
        files.append(panel_key)
        lines.append(ADD_PANEL_LINE.format(number=len(files)))
    prompt = with_ad_look(
        scene.job,
        "\n".join(
            part
            for part in [
                ADD_KEEP_LINE,
                f"Add only this: {on_product}",
                *lines,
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
                pictures=files,
                details={
                    "scene": scene.number,
                    "bare_key": bare_key,
                    "group": tool_group(call),
                },
            )
        except BlockedBySafetyFilter:
            notices.post_refused_by_the_filter(
                scene.job, "the scene's bare picture", "nothing was added to the product"
            )
            raise Refused(SHOT_REFUSED) from None
    return key, prompt


def tool_group(call: ToolCall) -> str:
    return str((call.arguments.get("wide") or {}).get("group") or "")


def _first_shot_picture(group: dict[str, Any], scene: int) -> str | None:
    """The final picture of the group's first shot (after its add step, if it has one), for a
    later shot of the group to match; waits for it while it is drawn. None for the first
    shot itself, with BARE_FIRST_MATCH=0, or when it never comes."""
    first = group["shots"][0]
    if not settings.BARE_FIRST_MATCH or first["scene"] == scene:
        return None
    adds = adds_on_product(str(first.get("on_product") or ""))
    purpose = ADD_PURPOSE if adds else SHOT_PURPOSE
    deadline = time.monotonic() + MATCH_WAIT_SECONDS
    while True:
        found = (
            ModelCall.objects.filter(
                purpose=purpose,
                outcome=ModelCall.Outcome.SUCCEEDED,
                handoff__details__group=group["group"],
                handoff__details__scene=first["scene"],
                output__has_key="file",
            )
            .order_by("-created_at", "-pk")
            .first()
        )
        if found is not None and isinstance(found.output, dict):
            return str(found.output["file"])
        failed = ModelCall.objects.filter(
            purpose__in=[SHOT_PURPOSE, ADD_PURPOSE],
            outcome=ModelCall.Outcome.FAILED,
            handoff__details__group=group["group"],
            handoff__details__scene=first["scene"],
        )
        if failed.exists() or time.monotonic() > deadline:
            return None
        time.sleep(MATCH_LOOK_SECONDS)
