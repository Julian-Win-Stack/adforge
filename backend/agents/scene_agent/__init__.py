"""Saved scene runs shared by the Producer and earlier scene cards."""

from django.db import transaction
from django.utils import timezone

from agents.models import ToolCall
from agents.owner_quotes import check_session_quotes
from chat.models import Message
from jobs import notices, work
from jobs.models import AgentFix, ProducedItem, Scene, SceneAgentRun, SceneStep

from . import lifecycle
from .keep_clip import kept_before, restore_earlier

SNAPSHOT = (*lifecycle.KEPT, "scene_pictures", "piece", "kind", "kind_why", "second_state")


def current_run(fixing: AgentFix) -> SceneAgentRun:
    return fixing.scene_runs.latest("created_at", "pk")


def started(step: SceneStep) -> AgentFix:
    with transaction.atomic():
        fixing, _ = AgentFix.objects.get_or_create(
            step=step,
            defaults={
                "is_scene_agent": True,
                "cap": lifecycle.DIRECT_CLIP_TRIES,
                "door": AgentFix.Door.OWNER,
                "goal": step.note,
                "first_clip": kept_before(step),
                "scene_before": {field: getattr(step.scene, field) for field in SNAPSHOT},
            },
        )
        SceneAgentRun.objects.get_or_create(
            agent_fix=fixing,
            number=1,
            defaults={
                "instruction": step.note,
                "scene_before": fixing.scene_before,
                "quotes": [
                    {"text": quote.text, "message_id": quote.message.pk}
                    for quote in check_session_quotes(
                        step.tool_call.session,
                        step.tool_call.arguments.get("quotes", []),
                        through=step.tool_call.read_up_to,
                    )
                ],
            },
        )
        return fixing


def abandon_run(
    fixing: AgentFix, run: SceneAgentRun, reason: str, *, fallback_clip: ProducedItem | None = None
) -> bool:
    """Close a run without a new choice while the caller holds the ad lock."""
    fixing.gave_up = reason
    fixing.finished_at = timezone.now()
    fixing.save(update_fields=["gave_up", "finished_at"])
    scene = Scene.objects.get(pk=fixing.step.scene_id)
    run.reason = reason
    run.finished_at = fixing.finished_at
    run.save(update_fields=["reason", "finished_at"])
    kept = restore_earlier(fixing, run, scene, fallback_clip=fallback_clip)
    if not kept:
        _leave_planned(scene)
    return kept


def checkpoint_ending(call: ToolCall, run: SceneAgentRun, result: str) -> str:
    """Commit the answer with the scene decision so a worker can replay it as made."""
    call.result = result
    call.scene_run = run
    call.answer = "made"
    call.save(update_fields=["result", "answer", "scene_run"])
    return result


def _leave_planned(scene: Scene) -> str:
    """Leave the scene planned and explain when a saved version has stale inputs."""
    clip = work._newest_clip(scene)
    reason = work.stale_clip_reason(scene, clip) if clip is not None else ""
    if reason:
        notices.post_notice(
            scene.job,
            notices.SCENE_CLIP_NOT_CURRENT,
            reason,
            Message.Level.PROBLEM,
            scene=scene.number,
        )
    elif clip is None and scene.status == Scene.Status.FINISHED:
        work.finish_with_clip(scene, None)
        return ""
    scene.plan_again()
    return reason
