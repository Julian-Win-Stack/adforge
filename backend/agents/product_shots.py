"""Draw an ad's product shots in one wide picture, side by side, as a guide for the people,
room and light; then draw each shot alone at full size from the real product photo first and
its panel second (prototype #1519). The wide picture is never filmed or cut into a starting
picture: a panel enlarged to the frame is soft."""

import io
from typing import Any, Literal

import PIL.Image
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field

from adforge import file_store
from gateway.gateway import EDIT_SIZE, edit_picture
from gateway.models import ModelCall
from jobs import cut_and_send, job_locks, library_items, product_look
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.scene_look import with_ad_look

from . import one_agent_scenes
from .loop import Refused
from .models import ToolCall
from .producer_common import AdTool
from .scene_agent import lifecycle
from .scene_agent.draw_starting_picture import current_picture, keep_picture
from .scene_agent.photos import SelectedPhoto
from .scene_agent.picture_check import check
from .scene_prompts import PRODUCT_DESIGN_LINE

PURPOSE = "draw_product_shots"
SHOT_PURPOSE = "draw_product_shot"
PANEL_TOOL = "draw_product_shot_panel"
PANEL_AGENT = "producer_panel"
WIDE_LOCK = 18
MOST_PANELS = 4
# The share of a panel's width trimmed off each side, for the dividing line.
TRIM = 0.012


def wide_size(count: int) -> str:
    """Up to three panels of 1152x2048; four panels of 960x1712 (the longest edge is 3840)."""
    if count <= 3:
        return f"{1152 * count}x2048"
    return "3840x1712"


class Shot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    description: str = Field(
        description="This shot's own picture: framing, pose, what the hands do, where the "
        "product is and how big it is in the frame. Not what the product looks like: code adds "
        "the real photos and the look line."
    )
    real_size: str = Field(description=one_agent_scenes.REAL_SIZE_BOX)
    product_words: Literal["none in view"] | list[one_agent_scenes.ProductWords] = Field(
        description=one_agent_scenes.PRODUCT_WORDS_BOX
    )
    product_photo: int | None = Field(
        default=None,
        description="For a set of different-looking pieces: the library number of the real "
        "photo of the piece this shot shows. Null otherwise.",
    )


class Redo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int
    change: str = Field(description="What to change in this shot's panel.")


class DrawProductShots(AdTool):
    """Draw an ad's product shots. Code first draws them together in one wide picture, side by
    side, each in its own tall panel: a guide that keeps the people, clothes, room and light
    the same from shot to shot. Code then draws each shot alone at full size from the shop's
    real product photo first and that shot's panel second, plus the look line, because a panel
    filmed as it is comes out soft. Each full-size picture is checked and arrives like a drawn
    picture. Two to four shots share one wide picture; five or more go as a second wide
    picture that gets the first as a guide. Shots in different places can be listed together,
    each with its own place in its description. A shot that does not show the product is drawn
    with draw_scene_picture. To redo a shot, give redo instead of shots: code draws only that
    shot again at full size from its same panel with your change; the wide picture and the
    other shots stay as they are."""

    name = "draw_product_shots"
    people_place_light: str = Field(
        default="",
        description="The people, the place and the light, written once for all the shots.",
    )
    picks: list[one_agent_scenes.CastPick] = Field(
        default_factory=list, description="The cast members in these shots, once."
    )
    shots: list[Shot] = Field(
        default_factory=list, description="The ad's product shots, in the ad's order."
    )
    redo: list[Redo] = Field(
        default_factory=list,
        description="Shots of an earlier wide picture to draw again; leave shots empty.",
    )

    def run(self, call: ToolCall) -> str:
        if bool(self.shots) == bool(self.redo):
            raise Refused("Give either shots (a new wide picture) or redo (shots to replace).")
        with transaction.atomic():
            if self.redo:
                specs = [self._redo_spec(call)]
            else:
                specs = self._new_specs(call)
            started: list[int] = []
            for spec in specs:
                for index, shot in enumerate(spec["shots"]):
                    if spec.get("only") and shot["scene"] not in spec["only"]:
                        continue
                    self._start_panel(call, spec, index, shot)
                    started.append(shot["scene"])
            call.result = (
                f"Started scenes {', '.join(map(str, started))}. Each scene's starting picture "
                "is drawn alone at full size from the real photo and its panel of the wide "
                "guide picture, checked, and arrives on its own."
            )
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result

    def _new_specs(self, call: ToolCall) -> list[dict[str, Any]]:
        if not self.people_place_light.strip():
            raise Refused("Write the people, place and light once in people_place_light.")
        numbers = [shot.scene for shot in self.shots]
        if len(set(numbers)) != len(numbers):
            raise Refused("Name each scene once.")
        for shot in self.shots:
            if not shot.description.strip() or not shot.real_size.strip():
                raise Refused(f"Scene {shot.scene} needs its description and real_size.")
        shots = [shot.model_dump() for shot in self.shots]
        groups = [shots[start : start + MOST_PANELS] for start in range(0, len(shots), MOST_PANELS)]
        specs: list[dict[str, Any]] = []
        for number, group in enumerate(groups):
            spec: dict[str, Any] = {
                "group": f"{call.pk}-{number}",
                "people_place_light": self.people_place_light.strip(),
                "cast": [pick.model_dump() for pick in self.picks],
                "shots": group,
            }
            if number:
                spec["guide_spec"] = specs[0]
            specs.append(spec)
        return specs

    def _redo_spec(self, call: ToolCall) -> dict[str, Any]:
        wanted = {redo.scene: redo.change.strip() for redo in self.redo}
        if any(not change for change in wanted.values()):
            raise Refused("Say what to change in each shot to redo.")
        job = one_agent_scenes.locked_scene(
            call, self.redo[0].scene, ad=self.ad, needs_clip=False
        ).job
        earlier = (
            ToolCall.objects.filter(session=call.session, job=job, tool=PANEL_TOOL)
            .order_by("-created_at", "-pk")
            .values_list("arguments", flat=True)
        )
        spec = next(
            (
                arguments["wide"]["spec"]
                for arguments in earlier
                if wanted.keys() <= {shot["scene"] for shot in arguments["wide"]["spec"]["shots"]}
            ),
            None,
        )
        if spec is None:
            raise Refused("No one wide picture holds all these scenes. Redo them from one.")
        if drawn_wide(spec["group"]) is None:
            raise Refused("That wide picture isn't drawn yet. Wait for its starting pictures.")
        return {**spec, "only": sorted(wanted), "changes": {str(k): v for k, v in wanted.items()}}

    def _start_panel(
        self, call: ToolCall, spec: dict[str, Any], index: int, shot: dict[str, Any]
    ) -> None:
        arguments = {
            "ad": self.ad,
            "scene": shot["scene"],
            "real_size": shot["real_size"],
            "product_words": shot["product_words"],
            "description": shot["description"],
            "picks": spec["cast"],
            "wide": {"spec": spec, "index": index},
        }
        panel = PanelPicture.model_validate(arguments)
        now = timezone.now()
        child = ToolCall.objects.create(
            session=call.session,
            job=call.job,
            agent=PANEL_AGENT,
            tool=PANEL_TOOL,
            call_id=f"{call.call_id}~{spec['group']}~{shot['scene']}",
            arguments=arguments,
            read_up_to=call.read_up_to,
            started_at=now,
            turn_stamp=call.turn_stamp,
        )
        scene = one_agent_scenes.locked_scene(child, panel.scene, ad=self.ad, needs_clip=False)
        child.job = scene.job
        child.save(update_fields=["job"])
        one_agent_scenes.require_idle_scene(scene)
        run, filing = one_agent_scenes.run_for_making(child, scene)
        if run is not None and run.starting_pictures >= run.starting_picture_limit:
            raise Refused(lifecycle.picture_tries_used_up(run, "starting"))
        panel.references(scene)
        one_agent_scenes.start_making_step(
            child,
            scene,
            SceneStep.Kind.DRAW_SCENE_PICTURE,
            run=run,
            note=panel.description,
            filing=filing,
        )
        child.result = f"Started scene {panel.scene}'s panel of the wide picture."
        child.answer = "made"
        child.finished_at = timezone.now()
        child.save(update_fields=["result", "answer", "finished_at"])


class PanelPicture(one_agent_scenes.DrawScenePicture):
    """Code's own call for one panel of a wide picture; the Producer never calls it."""

    name = PANEL_TOOL
    wide: dict[str, Any]


def drawn_wide(group: str) -> str | None:
    found = (
        ModelCall.objects.filter(
            purpose=PURPOSE,
            outcome=ModelCall.Outcome.SUCCEEDED,
            handoff__details__group=group,
        )
        .filter(Q(output__has_key="file"))
        .order_by("created_at")
        .first()
    )
    if found is None or not isinstance(found.output, dict):
        return None
    return str(found.output["file"])


def _product_photos(scene: Scene, panel: PanelPicture) -> tuple[list[SelectedPhoto], list[str]]:
    picks, _, changes = panel.references(scene)
    originals = {item.number: item for item in library_items.originals(scene.job)}
    numbers = [pick.item for pick in picks if pick.as_product]
    for shot in panel.wide["spec"]["shots"]:
        if shot.get("product_photo") in originals:
            numbers.append(shot["product_photo"])
    photos: list[SelectedPhoto] = []
    for number in dict.fromkeys(numbers):
        sent = product_look.as_sent(scene.job, originals[number])
        photos.append(
            SelectedPhoto(
                file=sent.file,
                line=f"Image {len(photos) + 1}: The product, a real photo of it (library photo "
                f"{number}). Match its design, colours and lettering exactly.",
                library_number=number,
                original_file=originals[number].file,
            )
        )
    return photos, changes


def _cast_pictures(scene: Scene, panel: PanelPicture, first: int) -> list[SelectedPhoto]:
    _, earlier, _ = panel.references(scene)
    return [
        SelectedPhoto(file=item.file, line=f"Image {first + number}: {take}", scene_picture=item.pk)
        for number, (item, take) in enumerate(earlier)
    ]


def _prompt(job: Job, spec: dict[str, Any], lines: list[str], guide_line: str) -> str:
    shots = spec["shots"]
    count = len(shots)
    panels = []
    for number, shot in enumerate(shots, 1):
        words = one_agent_scenes.listed_words(shot.get("product_words"))
        piece = (
            f" This panel shows the piece in library photo {shot['product_photo']}."
            if shot.get("product_photo")
            else ""
        )
        panels.append(
            f"Panel {number} (from the left): {shot['description']}{piece}\n"
            f"Real size in this panel: {shot['real_size']}"
            + (f"\nWords printed on the product, exactly as written:\n{words}" if words else "")
        )
    look = product_look.drawing_line(job)
    parts = [
        *lines,
        f"Make one wide image of {count} equal tall panels side by side, left to right, each a "
        "complete vertical phone photo of its own, with a thin white line between the panels. "
        "Every panel shows the same people, the same place, the same light and the same "
        "product.",
        guide_line,
        f"People, place and light: {spec['people_place_light']}",
        look,
        "The product is identical in every panel.",
        *panels,
        PRODUCT_DESIGN_LINE,
    ]
    return "\n".join(part for part in parts if part)


def wide_picture(scene: Scene, panel: PanelPicture, spec: dict[str, Any]) -> tuple[str, str]:
    """The group's wide picture and its prompt: drawn once, by whichever panel comes first."""
    group = spec["group"]
    with job_locks.one_at_a_time(WIDE_LOCK, group):
        product_look.ensure(scene.job)
        photos, _ = _product_photos(scene, panel)
        cast = _cast_pictures(scene, panel, len(photos) + 1)
        files = [photo.file for photo in photos] + [picture.file for picture in cast]
        lines = [photo.line for photo in [*photos, *cast]]
        guide_line = ""
        guide = spec.get("guide_key")
        if guide is None and spec.get("guide_spec") is not None:
            guide, _ = wide_picture(scene, panel, spec["guide_spec"])
        if guide is not None:
            files.append(guide)
            guide_line = (
                f"Image {len(files)} is an earlier wide picture of this ad's shots: keep the "
                "same people, the same room, the same light and the same product as in it."
            )
        prompt = with_ad_look(scene.job, _prompt(scene.job, spec, lines, guide_line))
        kept = drawn_wide(group)
        if kept is not None:
            return kept, prompt
        key = edit_picture(
            job=scene.job,
            purpose=PURPOSE,
            prompt=prompt,
            pictures=files,
            size=wide_size(len(spec["shots"])),
            details={"group": group, "scenes": [shot["scene"] for shot in spec["shots"]]},
        )
        return key, prompt


def cut_panel(wide_key: str, count: int, index: int) -> str:
    with PIL.Image.open(io.BytesIO(file_store.read(wide_key))) as wide:
        picture = wide.convert("RGB")
    width, height = picture.size
    step = width / count
    trim = step * TRIM
    box = (round(step * index + trim), 0, round(step * (index + 1) - trim), height)
    panel = picture.crop(box)
    out = io.BytesIO()
    panel.save(out, format="PNG")
    return file_store.save("wide_panel.png", out.getvalue())


def _shot_prompt(
    job: Job, spec: dict[str, Any], index: int, lines: list[str], panel_line: str
) -> str:
    shot = spec["shots"][index]
    words = one_agent_scenes.listed_words(shot.get("product_words"))
    piece = (
        f" This shot shows the piece in library photo {shot['product_photo']}."
        if shot.get("product_photo")
        else ""
    )
    change = (spec.get("changes") or {}).get(str(shot["scene"]))
    parts = [
        *lines,
        panel_line,
        "Draw this one shot as one complete, sharp vertical phone photo.",
        f"People, place and light: {spec['people_place_light']}",
        f"This shot: {shot['description']}{piece}",
        f"Real size in this shot: {shot['real_size']}",
        f"Words printed on the product, exactly as written:\n{words}" if words else "",
        (
            f"Change from the guide: {change} Where this change differs from the guide, the "
            "change wins."
            if change
            else ""
        ),
        product_look.drawing_line(job),
        PRODUCT_DESIGN_LINE,
    ]
    return "\n".join(part for part in parts if part)


def draw_panel(step: SceneStep) -> ProducedItem:
    old = step.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).first()
    if old is not None:
        return old
    call = step.tool_call
    window = call.scene_run
    assert window is not None
    scene = step.scene
    panel = PanelPicture.model_validate(call.arguments)
    spec = panel.wide["spec"]
    index = panel.wide["index"]
    wide_key, _ = wide_picture(scene, panel, spec)
    panel_key = cut_panel(wide_key, len(spec["shots"]), index)
    photos, changes = _product_photos(scene, panel)
    panel_number = len(photos) + 1
    panel_line = (
        f"Image {panel_number}: the guide for this shot, cut from a wide picture of this ad's "
        "shots. Keep its people, clothes, room, light, framing and pose, and draw the shot again "
        "as one complete, sharp photo. The product's look comes from the real photos and the "
        "written look, not from this guide."
    )
    cast = _cast_pictures(scene, panel, panel_number + 1)
    files = [photo.file for photo in photos] + [panel_key] + [picture.file for picture in cast]
    lines = [photo.line for photo in photos] + [picture.line for picture in cast]
    prompt = with_ad_look(scene.job, _shot_prompt(scene.job, spec, index, lines, panel_line))
    SceneStep.objects.filter(pk=step.pk, prompt="").update(prompt=prompt)
    key = edit_picture(
        job=scene.job,
        purpose=SHOT_PURPOSE,
        prompt=prompt,
        pictures=files,
        size=EDIT_SIZE,
        details={
            "group": spec["group"],
            "scene": panel.scene,
            "panel_index": index,
            "panel_key": panel_key,
            "wide_key": wide_key,
        },
    )
    colour = cut_and_send.planned_colour(scene)
    ruling = check(
        scene.job,
        key,
        photos,
        scene_step=step,
        colour=colour,
        starting=scene,
        making="starting picture",
    )
    return keep_picture(
        call,
        key,
        prompt=prompt,
        window=window,
        ruling=ruling,
        # The panel is recorded in form.wide, not as a sent photo: a sent picture with no
        # library number reads as a drawn place, and the scene's filming then calls the
        # starting picture out of date (jobs/scene_pictures.matches).
        photos=[*photos, *cast],
        colour=colour,
        form={
            "description": panel.description,
            "wide": {
                "key": wide_key,
                "group": spec["group"],
                "panels": len(spec["shots"]),
                "index": index,
                "panel_key": panel_key,
                "size": wide_size(len(spec["shots"])),
                "redo_change": (spec.get("changes") or {}).get(str(panel.scene)),
                "guide": spec.get("guide_key")
                or (drawn_wide(spec["guide_spec"]["group"]) if spec.get("guide_spec") else None),
            },
        },
        step=step,
        previous_picture=current_picture(call),
        code_changes=tuple(changes),
    )
