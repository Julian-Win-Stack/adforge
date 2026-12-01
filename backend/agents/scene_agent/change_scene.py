"""A scene's row changes independently of drawing and filming."""

from copy import deepcopy
from typing import Any, ClassVar, Literal

from django.db import transaction
from pydantic import Field, StrictInt, field_validator
from pydantic.json_schema import SkipJsonSchema

from agents.loop import Refused, Tool
from agents.models import ToolCall
from jobs import plan_edits, work
from jobs.models import QUALITY_FIELDS, Job, Scene
from jobs.owner_direction import (
    is_owner_line,
    keeps_exact_line,
    remember_line,
    tell_line_change,
    words_to_keep,
)
from jobs.scene_details import ProductState, TalkingStyle, packaging_photo_number
from jobs.scene_paths import describe_planned_scene

from . import cohesion, lifecycle

# change_line also clears the old action's selected pictures and video piece.
SNAPSHOT = (*lifecycle.KEPT, "scene_pictures", "piece", "kind", "kind_why", "second_state")


class ChangeScene(Tool):
    """Change your scene's row, drawing and filming nothing. For a scene on the plan form,
    change what it shows or says and keep its approved filming choices. A changed action
    is checked against the other scenes for the same product, size and shared objects.
    The answer reports mismatches. Changes are fact checked against the page and all
    owner messages, whose stated facts win."""

    name: ClassVar[str] = "change_scene"
    line: str = Field(description="The scene's exact line, kept or a new true one.")
    line_change_reason: str = Field(
        default="",
        description="When checked owner words must change for a fact problem or video-model "
        "limit, explain that specific reason; the owner is told the old and new lines.",
    )
    shows: str = Field(description="What the scene shows. Empty when it has no action.")
    usage: str = Field(description="How the product is used; empty when not needed.")
    result: str = Field(description="The result it shows, if any.")
    broll_kind: str = Field(
        max_length=Scene._meta.get_field("broll_kind").max_length,
        description="A short label for the scene, if any.",
    )
    person_shown: Literal["no face", "has face"]
    # Existing checkpoints may repeat "talking" on an already-talking scene.
    kind: Literal["broll"] | SkipJsonSchema[Literal["talking"]] | None = Field(
        default=None,
        description="Choose B-roll or omit to keep the scene's kind.",
    )
    kind_why: str | None = Field(
        default=None,
        description="An optional reason for the B-roll choice. Kept when omitted.",
    )
    talking_style: TalkingStyle | None = Field(
        default=None, description="For a talking scene, how she is filmed; kept when omitted."
    )
    product_state: ProductState | None = Field(
        default=None, description="For a talking scene, where the product is; kept when omitted."
    )
    shows_to_lens: bool | None = Field(
        default=None,
        description="Whether the action only shows the product to the lens. Kept when omitted.",
    )
    packaging_photo: StrictInt | None = Field(
        default=None,
        description="The library number of the packaging photo, for a box state; kept when "
        "omitted.",
    )

    @field_validator("packaging_photo")
    @classmethod
    def _a_library_number(cls, number: int | None) -> int | None:
        return packaging_photo_number(number)

    def run(self, call: ToolCall) -> str:
        from . import current_run

        assert call.agent_fix is not None
        fixing = call.agent_fix
        run = current_run(fixing)
        if run.finished_at is not None:
            raise Refused("the scene's run has ended.")
        scene = fixing.step.scene
        scene.refresh_from_db()
        before = {
            field.attname: deepcopy(getattr(scene, field.attname))
            for field in scene._meta.concrete_fields
        }
        checked_plan = bool(scene.on_screen)
        kind = self.kind or scene.kind
        wanted: dict[str, Any]
        if checked_plan:
            if kind != scene.kind:
                raise Refused("The Producer can change this scene's filming path in the plan.")
            if not self.shows.strip():
                raise Refused("the scene must say what it shows.")
            wanted = {"shows": self.shows.strip()}
        else:
            if scene.kind == Scene.Kind.BROLL and kind == Scene.Kind.TALKING:
                raise Refused("The producer can change this scene to talking in the plan.")
            kept = {field for field in QUALITY_FIELDS if getattr(self, field) is None}
            wanted = self.model_dump(exclude={"kind", "kind_why", "line_change_reason", *kept})
            why = (self.kind_why if self.kind_why is not None else scene.kind_why).strip()
            wanted.update(
                kind=kind,
                kind_why=why if kind == Scene.Kind.BROLL else "",
                person_shown=work.person_shown_for(kind, self.person_shown),
            )
        lifecycle._refuse_a_missing_own_place(
            scene, work.person_shown_in(scene) if checked_plan else wanted["person_shown"]
        )
        wanted["line"] = " ".join(self.line.split())
        if scene.sound == "music":
            if wanted["line"]:
                raise Refused("Leave the line blank for a scene with only music.")
        else:
            if not wanted["line"]:
                raise Refused("the scene's line cannot be blank.")
            lifecycle._validate_line(
                wanted["line"], owner_exact=keeps_exact_line(scene, wanted["line"])
            )
        if not checked_plan and self.packaging_photo is not None:
            missing = plan_edits.packaging_missing(scene, number=self.packaging_photo)
            if missing is not None:
                raise Refused(missing)
        for field in {"shows", "usage", "result", "broll_kind"} & wanted.keys():
            wanted[field] = wanted[field].strip()
        changed = [field for field in wanted if wanted[field] != getattr(scene, field)]
        if not changed:
            return "Nothing changed: the scene row is already this."
        if (
            wanted["line"] != scene.line
            and (scene.owner_words or is_owner_line(scene, scene.line))
            and not is_owner_line(scene, wanted["line"])
            and not self.line_change_reason.strip()
        ):
            raise Refused(
                "keep the owner’s exact line, or give line_change_reason naming the fact "
                "problem or video-model limit that requires changing it."
            )
        old_line = scene.line
        remember_line(scene)
        owner_words = words_to_keep(scene)
        old_action = scene.shows
        broll: dict[str, Any] = {
            field: wanted[field]
            for field in ("usage", "result", "broll_kind", "person_shown")
            if field in wanted
        }
        scene.change_line(wanted["line"], wanted["shows"], broll=broll, kind=kind)
        owner_replacement = is_owner_line(scene, wanted["line"]) and old_line != wanted["line"]
        if owner_replacement:
            remember_line(scene, replace=True)
        if not checked_plan:
            scene.kind_why = wanted["kind_why"]
            for field in QUALITY_FIELDS:
                if field in wanted:
                    setattr(scene, field, wanted[field])
            if scene.kind == Scene.Kind.BROLL:
                scene.clear_talking_fields()
        mismatch = (
            cohesion.checked(scene, old_action)
            if {"shows", "usage", "result"} & set(changed)
            else None
        )
        if {"kind", "person_shown"} & set(changed):
            scene.scene_pictures = []
            scene.piece = None
            scene.status = Scene.Status.PLANNED
        if {"line", "shows", "usage", "result"} & set(changed):
            _fact_checked(scene)
        saved_fields = [name for name, value in before.items() if getattr(scene, name) != value]
        also: list[str] = []
        with transaction.atomic():
            Job.objects.select_for_update().get(pk=scene.job_id)
            scene.refresh_from_db(fields=["number"])
            # External checks run without the ad lock. Save only this call's changes,
            # preserving overlays and other fields the producer changed meanwhile.
            live = Scene.objects.get(pk=scene.pk)
            for name in saved_fields:
                current = getattr(live, name)
                original, last = run.scene_edits.get(name, (current, current))
                run.scene_edits[name] = [
                    original if current == last else current,
                    getattr(scene, name),
                ]
            run.save(update_fields=["scene_edits"])
            scene.save(update_fields=saved_fields)
            if not checked_plan:
                also = plan_edits.keep_second_states(scene.job)
                scene.refresh_from_db(fields=["second_state"])
        tell_line_change(
            scene,
            old_line,
            scene.line,
            self.line_change_reason.strip()
            or "the scene’s line needed to match the checked facts and video-model limits.",
            [] if owner_replacement else owner_words,
        )
        if mismatch is not None:
            cohesion.record_finding(scene, mismatch)
            also.append(f"Cohesion check: {mismatch}")
        if checked_plan:
            also.append(describe_planned_scene(scene))
        return (
            f"The scene row changed: {', '.join(changed)}. Nothing was drawn or filmed. "
            + " ".join(also)
        ).rstrip()


def _fact_checked(scene: Scene) -> None:
    sent = work._to_check(scene)
    passed = lifecycle._passed(scene.job, scene.number)
    already = {
        side: lifecycle._side(sent.model_dump(), side) in passed[side] for side in lifecycle.CHECKED
    }
    if not all(already.values()):
        checked = work._ask_fact_check(
            scene.job,
            [sent],
            work._conversation(scene.job),
            pay_once=True,
        )
        verdict = checked.lines[0]
        blamed = ("line", "shows") if verdict.wrong == "both" else (verdict.wrong,)
        if verdict.verdict != "ok" and not all(already.get(side or "", False) for side in blamed):
            raise Refused(
                f"the fact check failed it: {verdict.problem} The page says: {verdict.page_says}"
            )
    scene.fact_checked = True
    scene.fact_check_input = ""
    scene.fact_problems = []
