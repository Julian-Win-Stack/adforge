"""End a scene run with the clip chosen from its finished work."""

from typing import Any, ClassVar

from django.conf import settings
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from pydantic import Field

from agents.loop import Refused, Tool
from agents.models import ToolCall
from chat.models import Message
from jobs import card_versions, notices, work
from jobs.models import AgentFix, AgentFixTry, Job, ProducedItem, Scene, SceneAgentRun, SceneStep

from . import lifecycle
from .media import judge_words

UNFINISHED_CHECK = "The clip was saved before its check finished."


class KeepClip(Tool):
    """Finish this run with one of its clips. The judge reports findings and you decide.
    Use a try's number, or 0 to keep the earlier clip in an owner-asked remake.
    """

    name: ClassVar[str] = "keep_clip"
    try_number: int = Field(alias="try", ge=0, description="The filmed try number, or 0 as above.")
    still_wrong: str = Field(
        description="What is wrong outside the clean part, including which side of the cut. "
        "Leave empty if the whole clip is clean."
    )
    clean_start: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description="First clean second in the source clip. Use 0 when the opening is clean.",
    )
    clean_end: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        description="End of the clean moving section in source seconds. For a wholly clean clip, "
        "use its actual duration. Give both times, or leave both blank if you cannot tell.",
    )

    def run(self, call: ToolCall) -> str:
        from . import current_run

        assert call.agent_fix is not None
        fixing = call.agent_fix
        with transaction.atomic():
            Job.objects.select_for_update().get(pk=fixing.step.scene.job_id)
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
            _keep(
                fixing,
                window,
                clip,
                snapshot=snapshot,
                still_wrong=words,
                clean_start=self.clean_start,
                clean_end=self.clean_end,
            )
            label = "the earlier clip" if self.try_number == 0 else f"try {self.try_number}"
            call.result = (
                f"Kept {label} for scene {fixing.step.scene.number}. {clean_section_words(clip)}"
            )
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return call.result


def _tries(window: SceneAgentRun) -> QuerySet[AgentFixTry]:
    return window.agent_fix.tries.filter(sent__scene_run=window.pk).select_related("clip", "step")


def keep_latest(fixing: AgentFix, window: SceneAgentRun, reason: str) -> bool:
    """Keep the last saved clip of this run, even if its check was interrupted."""
    filmed = (
        _tries(window)
        .filter(Q(clip__isnull=False) | Q(step__produced__kind=ProducedItem.Kind.CLIP))
        .order_by("number")
        .last()
    )
    if filmed is None:
        return False
    clip = filmed.clip
    if clip is None and filmed.step is not None:
        clip = filmed.step.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("pk").first()
    if clip is None:
        return False
    verdict = (clip.ruling or {}).get("verdict")
    incomplete = settings.QUALITY_CHECKS and verdict is None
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
            _keep(
                fixing,
                window,
                clip,
                snapshot=filmed.scene_row,
                still_wrong=(
                    UNFINISHED_CHECK
                    if incomplete
                    else judge_words(clip.ruling)
                    if verdict == "fail"
                    else ""
                ),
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


def restore_earlier(fixing: AgentFix, window: SceneAgentRun, scene: Scene) -> bool:
    """Undo tentative work and restore the earlier take when this was a remake."""
    earlier = fixing.first_clip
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
    reason: str = "",
    clean_start: float | None = None,
    clean_end: float | None = None,
) -> None:
    scene = Scene.objects.select_for_update().get(pk=fixing.step.scene_id)
    restore_edits(scene, fixing.scene_runs.all(), snapshot)
    if not work.says_the_line_as_it_stands(scene, clip):
        raise Refused(work.stale_clip_reason(scene, clip))

    _record_clean_section(clip, still_wrong, clean_start, clean_end)
    kept = _select_clip(scene, clip)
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


def _record_clean_section(
    clip: ProducedItem, outside: str, start: float | None, end: float | None
) -> None:
    ruling = clip.ruling or {}
    if start is not None or end is not None:
        if start is None or end is None or clip.seconds is None or not start < end <= clip.seconds:
            raise Refused("Give both clean times in order, within the clip's actual duration.")
    elif not outside:
        if "clean_section" in ruling:
            return
        if clip.seconds and ruling.get("verdict") == "pass":
            start, end = 0.0, clip.seconds
    clip.ruling = {**ruling, "clean_section": {"start": start, "end": end, "outside": outside}}
    clip.save(update_fields=["ruling"])


def clean_section_words(clip: ProducedItem) -> str:
    """Report source seconds and defects of the selected clip, including restored versions."""
    ruling = clip.ruling or {}
    section = ruling.get("clean_section")
    if section is None:
        if clip.seconds and ruling.get("verdict") == "pass":
            return f"Clean throughout (0 to {clip.seconds:g} s)."
        return "Clean seconds were not confirmed."
    start, end, outside = section["start"], section["end"], section["outside"]
    if start is None or end is None:
        words = "Clean seconds were not confirmed."
    elif start == 0 and end == clip.seconds and not outside:
        words = f"Clean throughout (0 to {end:g} s)."
    else:
        words = f"Clean from {start:g} to {end:g} s."
    return f"{words} {outside}" if outside else words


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
