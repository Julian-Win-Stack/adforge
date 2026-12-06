"""End a scene run with the clip chosen from its finished work."""

from dataclasses import replace
from decimal import Decimal
from functools import cache
from typing import Annotated, Any, ClassVar

from django.conf import settings
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from pydantic import BaseModel, Field, FiniteFloat, create_model

from agents.loop import Refused, Tool
from agents.models import ToolCall
from chat.models import Message
from gateway.types import ToolSpec
from jobs import assembly, card_versions, notices, work
from jobs.models import AgentFix, AgentFixTry, Job, ProducedItem, Scene, SceneAgentRun, SceneStep

from . import lifecycle

UNFINISHED_CHECK = "The clip was saved before its check finished."
CleanSeconds = Annotated[list[FiniteFloat], Field(min_length=2, max_length=2)]
CLEAN_SECONDS_HELP = (
    "Start and end in source seconds of one clean stretch that moves and shows what "
    "the shot is for. About two seconds helps viewers read the shot. Code keeps "
    "shorter stretches and says how long the scene will play. Code sorts reversed "
    "times and moves overlapping bounds inside the clip. The stretch must fit at least "
    "one frame of the ad. Null when clean all the way."
)


class KeepClip(Tool):
    """Finish this run with one of its clips. The judge reports findings and you decide.
    Use a try's number, or 0 to keep the earlier clip in an owner-asked remake.
    """

    name: ClassVar[str] = "keep_clip"
    try_number: int = Field(alias="try", ge=0, description="The filmed try number, or 0 as above.")
    still_wrong: str = Field(description="What is wrong outside the clean part. Empty if nothing.")
    clean_seconds: CleanSeconds | None = Field(default=None, description=CLEAN_SECONDS_HELP)

    @classmethod
    def spec(cls, *, asks_why: bool = False) -> ToolSpec:
        offered = super().spec(asks_why=asks_why)
        return replace(offered, arguments=_with_clean_seconds(offered.arguments))

    def run(self, call: ToolCall) -> str:
        from . import checkpoint_ending, current_run

        assert call.agent_fix is not None
        fixing = call.agent_fix
        with transaction.atomic():
            Job.with_dropped.select_for_update().get(pk=fixing.step.scene.job_id)
            if (
                not SceneStep.objects.select_for_update()
                .filter(pk=fixing.step_id, status=SceneStep.Status.RUNNING)
                .exists()
            ):
                raise Refused("this scene step has ended.")
            window = current_run(fixing)
            if window.finished_at is not None or call.created_at < window.created_at:
                raise Refused("this run has ended. Read the new note before choosing a clip.")
            if self.try_number == 0:
                if not lifecycle.owner_asked(window) or fixing.first_clip is None:
                    raise Refused("try 0 is only the earlier clip of an owner-asked remake.")
                clip = fixing.first_clip
                snapshot = fixing.scene_runs.earliest("number").scene_before
            else:
                filmed = _tries(window).filter(number=self.try_number, clip__isnull=False).first()
                if filmed is None or filmed.clip is None:
                    raise Refused("choose a filmed try from this run.")
                clip = filmed.clip
                snapshot = filmed.scene_row
            words = self.still_wrong.strip()
            note, clean_seconds, repair = self._clean_note(clip, words)
            kept_scene = _keep(
                fixing,
                window,
                clip,
                snapshot=snapshot,
                still_wrong=words,
                clean_seconds=clean_seconds,
            )
            record_repairs(kept_scene, repair)
            label = "the earlier clip" if self.try_number == 0 else f"try {self.try_number}"
            return checkpoint_ending(
                call, window, f"Kept {label} for scene {fixing.step.scene.number}.\n{note}"
            )

    def _clean_note(self, clip: ProducedItem, words: str) -> tuple[str, CleanSeconds | None, str]:
        if self.clean_seconds is None:
            # Old calls can report findings without timings.
            if words and "clean_seconds" in self.model_fields_set:
                raise Refused("mark the clean seconds when keeping a clip with findings.")
            note = f"What is still wrong: {words}" if words else "Clean all the way."
            return note, None, ""
        start, end = sorted(self.clean_seconds)
        if clip.seconds is None:
            raise Refused("give clean seconds within the clip's actual length.")
        start, end = min(max(start, 0), clip.seconds), min(max(end, 0), clip.seconds)
        if start >= end:
            raise Refused("give clean seconds within the clip's actual length.")
        duration = Decimal(str(end)) - Decimal(str(start))
        if duration < Decimal(1) / assembly.FRAME_RATE:
            raise Refused("Give clean seconds long enough for at least one frame of the ad.")
        fitted = [start, end]
        repair = (
            f"Code set the clean seconds to {start:g}-{end:g} s, inside the clip."
            if fitted != self.clean_seconds
            else ""
        )
        flaw = words or "No flaw named outside the clean seconds."
        note = f"Clean from {start:g} to {end:g} s. {flaw}"
        if repair:
            note += f" {repair}"
        if duration < 2:
            note += f" The scene will play at most {end - start:g} seconds of this clip."
        return note, fitted, repair


def record_repairs(scene: Scene, *repairs: str) -> None:
    if text := " ".join(filter(None, repairs)):
        notices.post_notice(
            scene.job, notices.CLIP_SELECTION_FITTED, text, Message.Level.INFO, scene=scene.number
        )


def kept_note(run: SceneAgentRun) -> str:
    """Read the selected clip's note from the same checkpoint that kept it."""
    result = (
        run.charged_tools.filter(tool=KeepClip.name, answer="made")
        .values_list("result", flat=True)
        .last()
    )
    heading, _, note = (result or "").partition("\n")
    # Older checkpoints stored findings on the heading's line.
    return note if " What is still wrong:" not in heading else ""


def _tries(window: SceneAgentRun) -> QuerySet[AgentFixTry]:
    return window.agent_fix.tries.filter(sent__scene_run=window.pk).select_related("clip", "step")


def keep_latest(fixing: AgentFix, window: SceneAgentRun, reason: str, *, finding: str = "") -> bool:
    """Keep a saved try when the agent stops, including one with an interrupted check."""
    candidates = (
        _tries(window)
        .filter(Q(clip__isnull=False) | Q(step__produced__kind=ProducedItem.Kind.CLIP))
        .distinct()
        .order_by("-number")
    )
    return any(_keep_saved(fixing, window, filmed, reason, finding) for filmed in candidates)


def _keep_saved(
    fixing: AgentFix, window: SceneAgentRun, filmed: AgentFixTry, reason: str, finding: str
) -> bool:
    clip = filmed.clip
    if clip is None and filmed.step is not None:
        clip = filmed.step.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("pk").first()
    if clip is None or (clip.ruling or {}).get("verdict") == "fail":
        # A completed failed check needs a scene agent's clean assessment before selection.
        return False
    incomplete = settings.QUALITY_CHECKS and (clip.ruling or {}).get("verdict") is None
    try:
        with transaction.atomic():
            if filmed.clip_id is None:
                clip.remake = filmed.number
                clip.change = window.instruction
                if incomplete:
                    clip.ruling = {**(clip.ruling or {}), "verdict": "not_checked"}
                clip.save(update_fields=["remake", "change", "ruling"])
                filmed.clip = clip
                filmed.passed = lifecycle.passes(filmed)
                filmed.save(update_fields=["clip", "passed"])
                if filmed.step is not None and filmed.step.finished_at is None:
                    lifecycle._done(filmed.step)
            clip_finding = UNFINISHED_CHECK if incomplete else ""
            _keep(
                fixing,
                window,
                clip,
                snapshot=filmed.scene_row,
                still_wrong=" ".join(part for part in (clip_finding, finding) if part),
                reason=reason,
            )
    except Refused:
        # It stays a version if an owner edit makes it unusable in the current plan.
        return False
    scene = fixing.step.scene
    notices.post_notice(
        scene.job,
        notices.CLIP_KEPT_WITHOUT_CHOICE,
        f"Scene {scene.number}: the agent stopped without choosing. Try {filmed.number} was kept.",
        Message.Level.PROBLEM,
        scene=scene.number,
    )
    return True


def kept_before(step: SceneStep) -> ProducedItem | None:
    """Snapshot the earlier selected clip, excluding raw renders from other runs."""
    return next(
        (
            version.clip
            for version in card_versions.shown(step.scene)
            if version.in_ad and version.clip.created_at < step.started_at
        ),
        None,
    )


def restore_earlier(
    fixing: AgentFix,
    window: SceneAgentRun,
    scene: Scene,
    *,
    fallback_clip: ProducedItem | None = None,
) -> bool:
    """Undo tentative work and restore the earlier take when this was a remake."""
    earlier = fallback_clip or fixing.first_clip
    windows = fixing.scene_runs.filter(number__lte=window.number)
    discarded = Q(pk=window.pk)
    if earlier is not None:
        # A failed remake also abandons edits from its superseded notes. During the
        # first make, later notes can build on the plan changed by an earlier run.
        last_kept = (
            windows.filter(kept__isnull=False)
            .order_by("-number")
            .values_list("number", flat=True)
            .first()
        )
        discarded |= Q(number__gt=last_kept or 0, reason=SceneAgentRun.SUPERSEDED)
    restore_edits(scene, windows.filter(discarded), {})
    if earlier is None or not work.says_the_line_as_it_stands(scene, earlier):
        return False
    fixing.kept = _select_clip(scene, earlier)
    fixing.save(update_fields=["kept"])
    return True


def restore_edits(scene: Scene, windows: QuerySet[SceneAgentRun], snapshot: dict[str, Any]) -> None:
    """Put back tentative scene-agent edits without overwriting later outside changes."""
    restored: dict[str, Any] = {}
    for edits in (
        windows.exclude(scene_edits={}).order_by("-number").values_list("scene_edits", flat=True)
    ):
        for field, (original, last) in edits.items():
            if restored.get(field, getattr(scene, field)) == last:
                restored[field] = original
    restored = {field: snapshot.get(field, original) for field, original in restored.items()}
    if restored:
        Scene.objects.filter(pk=scene.pk).update(**restored)
        scene.refresh_from_db()


def _keep(
    fixing: AgentFix,
    window: SceneAgentRun,
    clip: ProducedItem,
    *,
    snapshot: dict[str, Any],
    still_wrong: str,
    clean_seconds: CleanSeconds | None = None,
    reason: str = "",
) -> Scene:
    scene = Scene.objects.select_for_update().get(pk=fixing.step.scene_id)
    restore_edits(scene, fixing.scene_runs.all(), snapshot)
    if not work.says_the_line_as_it_stands(scene, clip):
        raise Refused(work.stale_clip_reason(scene, clip))
    kept = _select_clip(scene, clip)
    if clean_seconds is not None:
        start, end = clean_seconds
        scene.clean_seconds = {"clip": kept.pk, "start": start, "end": end}
        scene.save(update_fields=["clean_seconds"])
    window.kept = clip
    window.still_wrong = still_wrong
    window.reason = reason
    window.finished_at = timezone.now()
    window.save(update_fields=["kept", "still_wrong", "reason", "finished_at"])
    fixing.kept = kept
    fixing.passed = (
        kept if not still_wrong and (clip.ruling or {}).get("verdict") != "fail" else None
    )
    fixing.finished_at = window.finished_at
    fixing.save(update_fields=["kept", "passed", "finished_at"])
    if still_wrong:
        notices.post_notice(
            scene.job,
            notices.CLIP_KEPT_WITH_FINDINGS,
            f"Scene {scene.number}: kept clip with findings. {still_wrong}",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
    return scene


def _select_clip(scene: Scene, clip: ProducedItem) -> ProducedItem:
    current = scene.current_picture()
    picture = clip.picture
    bring_back_picture = picture is not None and (current is None or current.file != picture.file)
    if work._newest_clip(scene) == clip and not bring_back_picture:
        work.finish_with_clip(scene, clip)
        return clip
    number = next(version.number for version in work.versions(scene) if version.clip == clip)
    if bring_back_picture and picture is not None:
        picture, _ = work.bring_back_picture(picture, back_to=number)
    return work.bring_back_clip(clip, picture=picture, back_to=number)


@cache
def _with_clean_seconds(offered: type[BaseModel]) -> type[BaseModel]:
    """The offered arguments with `clean_seconds` described again for the model. Made once per
    shape, so every turn offers the same class."""
    return create_model(
        KeepClip.__name__,
        __base__=offered,
        clean_seconds=(
            CleanSeconds | None,
            Field(description=KeepClip.model_fields["clean_seconds"].description),
        ),
    )
