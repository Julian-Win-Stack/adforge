"""A voice change the owner asked for, made on the Producer's one call (#1376) and kept in the
normal tool checkpoints so a call run again after a restart changes nothing twice."""

from datetime import datetime

from jobs.models import Job, Scene
from jobs.pace import h3_clip_seconds, h3_planned_clip_seconds
from jobs.plan_form import EARLIER_PRESENTER

from .ad_approvals import VOICE_CHANGED as _APPLIED
from .ad_approvals import voice_change_checkpoint
from .loop import Refused
from .models import ToolCall
from .producer_common import _scenes


def affected_scenes(job: Job, *, look: bool, voice: bool) -> list[Scene]:
    """Scenes that use a changed voice or show a changed saved person."""
    return [
        scene
        for scene in job.scenes.exclude(kind=Scene.Kind.TEXT).order_by("number")
        if (voice and scene.sound != "music")
        or (look and (scene.kind == Scene.Kind.TALKING or scene.portrait_shown() is not None))
    ]


def refilm_scope(job: Job, scenes: list[Scene]) -> str:
    if len(scenes) == job.scenes.count():
        return "every scene"
    return _scenes([scene.number for scene in scenes])


def check_lines_fit(scenes: list[Scene]) -> None:
    """Refuse a voice change while a scene's line no longer fits one clip: the video model
    films a clip of a few seconds, so a longer line can't be said in it."""
    try:
        for scene in scenes:
            if scene.sound == "music" and scene.seconds is not None:
                h3_planned_clip_seconds(scene.seconds)
            else:
                h3_clip_seconds(len(scene.line.split()))
    except ValueError as error:
        raise Refused(
            f"{error} Run the planning checks for shorter lines before changing the voice."
        ) from error


def completed(call: ToolCall) -> str | None:
    """A committed result can finish a recovered tool without repeating its changes."""
    return call.result if call.result.startswith(_APPLIED) else None


def checkpoint(call: ToolCall, *, voice_changed: bool, text: str) -> str:
    """Keep structured recovery state in the existing checkpoint, with its explanation.

    The producer commits this alongside the description and attachments. Its loop later
    keeps the same result when it marks the tool finished.
    """
    call.result = voice_change_checkpoint(voice_changed=voice_changed) + text
    call.save(update_fields=["result"])
    return call.result


def changed_after(job: Job, started: datetime) -> bool:
    """Whether a voice change supersedes work that started before it."""
    applied = ToolCall.objects.filter(
        job=job,
        tool="remake_person",
        result__startswith=voice_change_checkpoint(voice_changed=True),
        created_at__gt=started,
    )
    return any(
        name is None or (isinstance(name, str) and name.strip() == EARLIER_PRESENTER)
        for name in applied.values_list("arguments__name", flat=True)
    )
