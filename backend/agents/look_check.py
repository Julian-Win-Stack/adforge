"""When the shop owner says the product looks wrong in a scene (#1560): the look line is
checked before the scene's pictures are redone.

The filing's yes/no box (agents.one_agent_changes.FileSceneChange) hands the Producer the look
line's saved parts, the real photos that go as the product and the scene's starting picture.
The tools that redo the scene's pictures are refused until check_product_look answers (Julian,
Dec 10 2026: boxes and code carry this, not a tip, as a wrong look line makes the product wrong
in every picture). Its answer saves the changed parts, and code then redoes the scene's
starting picture the way it was drawn, and its end picture once the new start is in."""

import json
from typing import Any, Literal

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from pydantic import Field

from chat.models import Message
from gateway.types import Image
from jobs import as_the_product, cut_and_send, notices, product_look
from jobs.models import Job, ProducedItem, Scene, SceneStep

from . import one_agent_changes, one_agent_scenes, product_shots
from .loop import Refused, ToolResult, on_hold
from .models import PRODUCT_SHOT_AGENT, AskedChangeFiling, ToolCall
from .producer_common import AdTool
from .producer_page import LookPartChange, look_changes, save_look_changes
from .scene_agent import lifecycle, product_repair, zoomed_guide
from .scene_agent.draw_starting_picture import DRAW_PURPOSE
from .scene_agent.make_end_picture import newest_for
from .scene_agent.photos import evidence_photos
from .scene_agent.picture_check import check

RIGHT = "right"
PRODUCT_ONLY = "fix only the product"
WHOLE = "draw the picture again"
FIX_FACTS = (
    f'"{PRODUCT_ONLY}": code redraws just the small square around the product. It can change '
    "the product's shape, parts and colour. It cannot change its size or where it sits. "
    f'Everything else in the picture stays. "{WHOLE}": the whole picture is drawn new. Use it '
    "when the size or the place is wrong, or when something else in the picture must change."
)
NOT_FOUND = (
    "The product was not found in scene {scene}'s starting picture, so nothing was drawn"
    '{saved}. Answer check_product_look again with fix "{whole}".'
)
EDIT_TOOL = "edit_scene_picture"
END_TOOL = "make_end_picture"
CHANGE_LINE = "Change from the earlier picture: {change}"
NO_LOOK_LINE = (
    "This product has no look line: it couldn't be written from the photos, so code draws "
    "the product from the real photos alone. Answer check_product_look with look_line "
    '"right" and say what must change in the picture, or give the parts to write.'
)
NEXT_STEP = (
    "Next step: answer check_product_look for scene {scene} before redoing this scene's "
    "pictures. Compare the look line with the real photos: give each part that is wrong with "
    'its new words, or "right" when the look line is right and only this picture is wrong, '
    "with what must change in it, and how to fix it (fix). Code then redoes the scene's "
    "pictures. Until then "
    "draw_scene_picture, edit_scene_picture, draw_product_shots and make_end_picture are "
    "refused for this scene."
)
NO_FILING = (
    "Scene {scene} has no filed change that says the product looks wrong and waits for this "
    "answer. File the owner's change with file_scene_change, product_looks_wrong true, first."
)
OUT_OF_DATE = (
    "A clip filmed from the old starting picture is out of date: film the scene again once "
    "the new pictures are there."
)


def hand_over(scene: Scene) -> tuple[str, list[Image]]:
    """What the filing's answer carries when its box says the product looks wrong: the look
    line's saved parts by name, the real photos that go as the product (as a drawing sends
    them), the scene's current starting picture, and the next step."""
    job = scene.job
    product = job.product
    product.refresh_from_db()
    parts = product_look.saved_parts(product)
    if parts is None:
        told = NO_LOOK_LINE
    else:
        listed = "\n".join(
            f"- {name} ({label}): {getattr(parts, name).strip() or '(empty)'}"
            for name, label in product_look.PART_NAMES.items()
        )
        told = f"The look line's saved parts, by name:\n{listed}"
    pictures: list[Image] = []
    chosen = as_the_product.chosen(
        job, job.product_photos, colour=cut_and_send.planned_colour(scene)
    )
    for item in chosen.photos:
        sent = as_the_product.sent_as(job, item)
        pictures.append(
            Image(label=f"Library photo {item.number}, a real photo of the product", key=sent.file)
        )
    if pictures:
        told += (
            "\nThe real photos that go as the product: "
            + ", ".join(each.label.split(",")[0] for each in pictures)
            + "."
        )
    picture = product_look.current_starting_picture(scene.pk)
    if picture is not None:
        pictures.append(Image(label=f"Scene {scene.number}, starting picture", key=picture.file))
    # Prototype (#1587 round 3): a tiny product's enlarged real main part, and the drawn
    # product enlarged the same way, so a wrong part can be seen.
    guides = zoomed_guide.safe_guides(job)
    for guide in guides:
        pictures.append(
            Image(
                label=f"Library photo {guide.photo}, enlarged on the product's main part",
                key=guide.file,
            )
        )
    if guides and picture is not None:
        try:
            cut = zoomed_guide.drawn_cut(
                job, picture.file, guides, f"{picture.file.rsplit('.', 1)[0]}-zoom.png"
            )
        except Exception:
            cut = None
        if cut is not None:
            pictures.append(
                Image(
                    label=f"Scene {scene.number}, starting picture, enlarged on the product",
                    key=cut[0],
                )
            )
    return f"{told}\n{NEXT_STEP.format(scene=scene.number)}", pictures


class CheckProductLook(AdTool):
    """Answer about the look line after filing an owner's change that says the product itself
    looks wrong in a scene. Costs nothing itself. Give the look line parts that are wrong,
    each with its new words (every part you don't name stays as it is), or "right" when the
    look line is right and only this picture is wrong. Code saves the parts, then redoes the
    scene's starting picture the way it was drawn, with the real photos, the current look line
    and your picture change, and its end picture once the new start is in."""

    name = one_agent_changes.CHECK_LOOK_TOOL
    scene: int
    look_line: Literal["right"] | list[LookPartChange] = Field(
        description='The look line parts that are wrong, each with its whole new words, or "right"'
        " when the look line is right and only this picture is wrong."
    )
    picture_change: str = Field(
        default="",
        description="What must change in the picture, in your words. Required when look_line "
        "is right.",
    )
    fix: Literal["fix only the product", "draw the picture again"] | None = Field(
        default=None, description=f"How code fixes the picture. {FIX_FACTS}"
    )

    def run(self, call: ToolCall) -> str | ToolResult:
        if call.answer == "made" and call.result:
            return call.result
        if self.fix is None:
            raise Refused(f"fix is blank. Choose one: {FIX_FACTS}")
        right = self.look_line == RIGHT
        changes: dict[str, str] = {}
        twice: list[str] = []
        if right:
            if not self.picture_change.strip():
                raise Refused(
                    "picture_change is empty. Say what must change in the picture when the "
                    "look line is right."
                )
        else:
            assert not isinstance(self.look_line, str)
            if not self.look_line:
                raise Refused(
                    'look_line is empty. Give each wrong part with its new words, or "right".'
                )
            changes, twice = look_changes(self.look_line)
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            if one_agent_changes.waiting_look_check(scene) is None:
                raise Refused(NO_FILING.format(scene=scene.number))
            job = scene.job
        lines: list[str] = []
        if changes:
            # Out of the ad's lock: a look line still being written is waited for.
            unwritten = save_look_changes(job, changes)
            lines.append(
                f"Changed the look line's {', '.join(changes)}. The look line had not been "
                "written, so it now holds only these parts."
                if unwritten
                else f"Changed the look line's {', '.join(changes)}; every other part is as it was."
            )
            if twice:
                lines.append(f"{', '.join(twice)} was named twice, so the last words are kept.")
        else:
            lines.append("The look line stays as it is.")
        fixed: tuple[str, list[Image]] | None = None
        if self.fix == PRODUCT_ONLY:
            fixed = self._fix_product(scene, changes)
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            filing = one_agent_changes.waiting_look_check(scene)
            if filing is None:
                raise Refused(NO_FILING.format(scene=scene.number))
            # One answer settles every waiting filing of the scene.
            AskedChangeFiling.objects.filter(
                coverage__scene=scene, product_looks_wrong=True, look_checked__isnull=True
            ).update(look_checked=call)
            filing.refresh_from_db()
            if fixed is not None:
                lines.append(self._keep_fixed(scene, fixed[0]))
            else:
                lines.append(self._redo(call, scene, filing))
            if changes and (
                older := product_look.drawn_with_an_older_look(call.session, leave_out=scene.pk)
            ):
                lines.append(product_look.older_look_line(older))
            call.result = "\n".join(lines)
            call.answer = "made"
            call.pictures = [
                {"label": each.label, "key": each.key} for each in (fixed[1] if fixed else [])
            ]
            call.save(update_fields=["result", "answer", "pictures"])
        if fixed:
            return ToolResult(call.result, fixed[1])
        return call.result

    def _fix_product(self, scene: Scene, changes: dict[str, str]) -> tuple[str, list[Image]]:
        """Redraw only the product's square in the scene's starting picture and its newest
        end picture (prototype, #1587 round 3). Saves nothing yet: what `_keep_fixed` keeps."""
        job = scene.job
        old = product_look.current_starting_picture(scene.pk)
        if old is None or old.step is None:
            raise Refused(
                f"Scene {scene.number} has no starting picture yet, so nothing was drawn."
            )
        colour = cut_and_send.planned_colour(scene) or ""
        words = (
            " ".join(
                filter(
                    None,
                    [
                        self.picture_change.strip(),
                        "; ".join(f"{name}: {text}" for name, text in changes.items()),
                    ],
                )
            )
            or "Make the product match the real product exactly."
        )
        made: dict[str, Any] = {"start": old.pk}
        pictures: list[Image] = []

        def one(item: ProducedItem, starting: bool) -> dict[str, Any] | None:
            from .scene_agent.new_place_photo import holds_paste

            # Prototype (real product in scene): the model redraw never runs on real pixels.
            if holds_paste(item):
                return None
            step = item.step
            assert step is not None
            photos = evidence_photos(item if starting else item.made_from or item)

            def checked(key: str) -> dict[str, object]:
                return check(
                    job,
                    key,
                    photos,
                    scene_step=step,
                    colour=colour,
                    starting=scene if starting else None,
                    for_owner=starting,
                    making="starting picture" if starting else "end picture",
                )

            key, ruling, record = product_repair.repair(
                job, item.file, dict(item.ruling or {}), recheck=checked, colour=colour, asked=words
            )
            if record is None or record.get("skipped") or key == item.file:
                return None
            return {"key": key, "ruling": ruling, "record": record}

        start = one(old, True)
        if start is None:
            raise Refused(
                NOT_FOUND.format(
                    scene=scene.number,
                    saved="; the look line changes above are saved" if changes else "",
                    whole=WHOLE,
                )
            )
        made["start_fixed"] = start
        label = f"Scene {scene.number} starting picture"
        pictures.append(
            Image(label=f"{label}, before: the product enlarged", key=start["record"]["patch"])
        )
        kept = start["record"]["redrawn"][start["record"]["kept_try"]]
        pictures.append(Image(label=f"{label}, after: the product redrawn", key=kept))
        pictures.append(Image(label=f"{label}, after, whole", key=start["key"]))
        end = newest_for(old)
        if end is not None and end.step is not None:
            made["end"] = end.pk
            fixed_end = one(end, False)
            if fixed_end is not None:
                made["end_fixed"] = fixed_end
        return json.dumps(made), pictures

    def _keep_fixed(self, scene: Scene, made_json: str) -> str:
        """Keep the redrawn pictures as the scene's newest ones; what the Producer is told."""
        made = json.loads(made_json)
        old = ProducedItem.objects.get(pk=made["start"])
        start = _copy(old, made["start_fixed"], made_from=old.made_from)
        told = (
            f"Code redrew only the product in scene {scene.number}'s starting picture (new "
            f"starting picture {start.pk}); everything else stayed. The check on it: "
            f"{json.dumps(start.ruling)}."
        )
        if "end_fixed" in made:
            end = _copy(
                ProducedItem.objects.get(pk=made["end"]), made["end_fixed"], made_from=start
            )
            told += f" Its end picture was fixed the same way (end picture {end.pk})."
        elif "end" in made:
            told += (
                " Its end picture could not be fixed this way; make it again from the new start."
            )
        return f"{told} {OUT_OF_DATE}"

    def _redo(self, call: ToolCall, scene: Scene, filing: AskedChangeFiling) -> str:
        """Start the scene's starting picture again the way it was drawn; what is told."""
        old = product_look.current_starting_picture(scene.pk)
        if old is None:
            return f"Scene {scene.number} has no starting picture yet, so nothing was redrawn."
        found = drawn_from(old)
        if found is None:
            return _not_redone(
                scene,
                f"Scene {scene.number}'s starting picture wasn't drawn by draw_scene_picture or "
                "draw_product_shots, so code redrew nothing. Draw it again yourself.",
            )
        root, edits = found
        change = " ".join(
            each.strip() for each in [*edits, self.picture_change] if each and each.strip()
        )
        try:
            with transaction.atomic():
                if root.tool == product_shots.SHOT_TOOL:
                    how = "from its same panel of the wide guide picture"
                    earlier = str(root.arguments.get("change") or "").strip()
                    _shot(call, self.ad, scene, root, " ".join(filter(None, [earlier, change])))
                else:
                    how = "from its saved request"
                    _draw(call, scene, root, change)
        except Refused as refusal:
            return _not_redone(scene, f"Nothing was drawn for scene {scene.number}: {refusal}")
        told = (
            f"Started scene {scene.number}'s starting picture again {how}, with the real "
            "photos and the current look line"
            + (" and your picture change" if self.picture_change.strip() else "")
            + ". It arrives, checked, like any redone picture."
        )
        end = newest_for(old)
        if end is not None and (form := (end.sent or {}).get("form")):
            filing.end_change = form
            filing.save(update_fields=["end_change"])
            told += (
                " Its end picture is made again from the new starting picture, with the same "
                "end change, once the new starting picture is in."
            )
        return f"{told} {OUT_OF_DATE}"


def _copy(
    item: ProducedItem, fixed: dict[str, Any], *, made_from: ProducedItem | None
) -> ProducedItem:
    """A new version of `item` with the redrawn file and its check."""
    version = (
        ProducedItem.objects.filter(job=item.job, scene=item.scene, kind=item.kind).aggregate(
            last=Max("version")
        )["last"]
        or 0
    ) + 1
    sent = {**(item.sent or {}), "product_repair": fixed["record"], "fixed_from": item.pk}
    copy = ProducedItem.objects.get(pk=item.pk)
    copy.pk = None
    copy.id = None
    copy.version = version
    copy.file = fixed["key"]
    copy.ruling = fixed["ruling"]
    copy.sent = sent
    copy.made_from = made_from
    copy.save()
    return copy


def _not_redone(scene: Scene, told: str) -> str:
    """Record that code redid nothing after a look check, and give what the Producer is told."""
    notices.post_notice(
        scene.job,
        notices.LOOK_CHECK_REDO_NOT_STARTED,
        told,
        Message.Level.PROBLEM,
        scene=scene.number,
    )
    return told


def drawn_from(picture: ProducedItem) -> tuple[ToolCall, list[str]] | None:
    """The draw_scene_picture or product-shot call a starting picture comes from, following
    its edits back, and each edit's change in order; None for a picture not drawn."""
    edits: list[str] = []
    while picture.step is not None:
        made_by = picture.step.tool_call
        if made_by.tool == EDIT_TOOL and picture.step.picture is not None:
            edits.insert(0, str(made_by.arguments.get("change") or ""))
            picture = picture.step.picture
            continue
        if made_by.tool in (DRAW_PURPOSE, product_shots.SHOT_TOOL):
            return made_by, edits
        return None
    return None


def _shot(call: ToolCall, ad: int | None, scene: Scene, root: ToolCall, change: str) -> None:
    """Redo a product shot from its same panel, as draw_product_shots' redo does."""
    group: dict[str, Any] = root.arguments["wide"]
    if product_shots.drawn_wide(group["group"]) is None:
        raise Refused(product_shots.NOT_DRAWN.format(scenes=scene.number))
    product_shots._start_shot(call, ad, group, int(root.arguments["index"]), change)


def _draw(call: ToolCall, scene: Scene, root: ToolCall, change: str) -> None:
    """Draw a drawn picture again from its saved request, with the picture change."""
    arguments = dict(root.arguments)
    if change:
        arguments["description"] = (
            f"{arguments.get('description', '')}\n{CHANGE_LINE.format(change=change)}"
        )
    child = ToolCall.objects.create(
        session=call.session,
        job=scene.job,
        agent=PRODUCT_SHOT_AGENT,
        tool=DRAW_PURPOSE,
        call_id=f"{call.call_id}~{scene.number}",
        arguments=arguments,
        read_up_to=call.read_up_to,
        started_at=timezone.now(),
        turn_stamp=call.turn_stamp,
    )
    tool = one_agent_scenes.DrawScenePicture.model_validate(arguments)
    locked = one_agent_scenes.locked_scene(child, scene.number, ad=tool.ad, needs_clip=False)
    one_agent_scenes.require_idle_scene(locked)
    run, filing = one_agent_scenes.run_for_making(child, locked)
    if run is not None and run.starting_pictures >= run.starting_picture_limit:
        raise Refused(lifecycle.picture_tries_used_up(run, "starting"))
    tool.references(locked)
    one_agent_scenes.start_making_step(
        child,
        locked,
        SceneStep.Kind.DRAW_SCENE_PICTURE,
        run=run,
        note=change or tool.description,
        filing=filing,
    )
    child.result = f"Started scene {locked.number}'s starting picture again."
    child.answer = "made"
    child.finished_at = timezone.now()
    child.save(update_fields=["result", "answer", "finished_at"])


def after_redrawn(step: SceneStep, made: ProducedItem | None) -> str:
    """Once a starting picture check_product_look started is in, start its end picture again
    from it with the end change the replaced one was made with; what the Producer is told."""
    call = step.tool_call
    if made is None or call.agent != PRODUCT_SHOT_AGENT or "~" not in call.call_id:
        return ""
    scene = step.scene
    filing = (
        AskedChangeFiling.objects.filter(
            look_checked__session_id=call.session_id,
            look_checked__call_id=call.call_id.split("~")[0],
            coverage__scene=scene,
        )
        .exclude(end_change={})
        .first()
    )
    if filing is None:
        return ""
    form = dict(filing.end_change)
    filing.end_change = {}
    filing.save(update_fields=["end_change"])
    run = call.scene_run
    if run is None or Job.with_dropped.get(pk=scene.job_id).dropped_at is not None:
        return ""
    again = (
        f"make it with make_end_picture from this picture, change {form['change']!r}, if the "
        "scene still needs it."
    )
    if on_hold(call.session):
        # Never start paid work while the owner's pause holds the chat.
        return " " + _not_redone(
            scene, f"Its end picture wasn't made again, as the owner paused the work: {again}"
        )
    if run.end_pictures >= run.end_picture_limit:
        return " " + _not_redone(
            scene,
            f"Its end picture wasn't made again: {lifecycle.picture_tries_used_up(run, 'end')}",
        )
    # This step is done; it is saved as finished right after this answer.
    SceneStep.objects.filter(pk=step.pk).update(status=SceneStep.Status.FINISHED)
    child = ToolCall.objects.create(
        session=call.session,
        job=scene.job,
        agent=PRODUCT_SHOT_AGENT,
        tool=END_TOOL,
        call_id=f"{call.call_id}~end",
        arguments={
            "ad": call.arguments.get("ad"),
            "scene": scene.number,
            "picture": made.pk,
            "change": form["change"],
            "keep": form.get("keep", []),
        },
        read_up_to=call.read_up_to,
        started_at=timezone.now(),
        turn_stamp=call.turn_stamp,
    )
    try:
        with transaction.atomic():
            one_agent_scenes.start_making_step(
                child,
                scene,
                SceneStep.Kind.END_SCENE_PICTURE,
                run=run,
                note=form["change"],
                picture=made,
            )
    except Refused as refusal:
        child.delete()
        return " " + _not_redone(
            scene, f"Its end picture wasn't made again: {refusal} Otherwise {again}"
        )
    child.result = f"Started scene {scene.number}'s end picture again."
    child.answer = "made"
    child.finished_at = timezone.now()
    child.save(update_fields=["result", "answer", "finished_at"])
    return (
        " Code started its end picture again from this picture, with the same end change; "
        "it arrives on its own."
    )
