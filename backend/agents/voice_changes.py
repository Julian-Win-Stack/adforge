"""A voice-change approval request and its consent, kept in the normal tool checkpoints.

The request describes one proposal and the current ad. A later whole owner reply confirming
that request allows the producer to replace the baked-in voice.
"""

import hashlib
import json
from datetime import datetime
from typing import Any

from chat import messages
from chat.models import Message
from jobs.models import Job, Scene
from jobs.pace import h3_clip_seconds, h3_planned_clip_seconds
from jobs.plan_form import EARLIER_PRESENTER

from .ad_approvals import VOICE_CHANGED as _APPLIED
from .ad_approvals import VOICE_OFFER as _QUOTE
from .ad_approvals import confirms_offer, named_offer, voice_change_checkpoint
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


def _fingerprint(job: Job, proposal: dict[str, Any], scenes: list[Scene]) -> str:
    scene_state = []
    for scene in sorted(scenes, key=lambda scene: scene.pk):
        kept: dict[str, Any] = {"pk": scene.pk, "line": scene.line, "kind": scene.kind}
        if scene.on_screen:
            kept.update(
                sound=scene.sound,
                seconds=scene.seconds,
                saved_person_in_shot=scene.saved_person_in_shot,
            )
        if scene.people is not None:
            kept.update(people=scene.people, speaker=scene.speaker)
        scene_state.append(kept)
    state = {
        "proposal": proposal,
        "person": (
            next(
                (member for member in job.cast or [] if member["name"] == proposal["name"]),
                None,
            )
            if "name" in proposal
            else [job.person_gender, job.person_looks, job.person_voice]
        ),
        "scenes": scene_state,
    }
    return hashlib.sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()


def _request(
    job: Job,
    call: ToolCall,
    scenes: list[Scene],
    fingerprint: str,
    *,
    description: str,
    reason: str = "",
) -> str:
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
    scope = refilm_scope(job, scenes)
    question = named_offer(
        job,
        reason + description + f" means filming {scope} again. Would you like me to go ahead?",
    )
    if not call.session.messages.filter(
        role=Message.Role.AGENT, text=question, created_at__gte=call.created_at
    ).exists():
        messages.add(call.session, role=Message.Role.AGENT, text=question)
    return (
        _QUOTE
        + json.dumps({"fingerprint": fingerprint, "question": question, "approval": call.pk})
        + "\nNothing changed. The chat asked the owner. Wait for their reply. After they agree, "
        "call remake_person with this approval number and their full reply as confirmation."
    )


def consent(
    job: Job,
    call: ToolCall,
    proposal: dict[str, Any],
    scenes: list[Scene],
    *,
    request_id: int | None,
    confirmation: str | None,
    description: str = "",
) -> str | None:
    """Request approval, or allow precisely the proposed change after full-message consent.

    The request's immutable result and arguments are its
    checkpoint, and the later call keeps the owner's full confirmation in its arguments.
    """
    fingerprint = _fingerprint(job, proposal, scenes)
    change = "look and voice" if proposal.get("remake") == "both" else "voice"
    offer_description = description or f"Changing the {change}"
    if request_id is None:
        return _request(job, call, scenes, fingerprint, description=offer_description)
    quoted = ToolCall.objects.filter(
        pk=request_id,
        session=call.session,
        job=job,
        tool="remake_person",
        finished_at__lt=call.created_at,
    ).first()
    if quoted is None or not quoted.result.startswith(_QUOTE):
        raise Refused(
            "that voice-change approval request does not exist in this ad. Ask for approval first."
        )
    record = json.loads(quoted.result.removeprefix(_QUOTE).split("\n", 1)[0])
    if record["fingerprint"] != fingerprint:
        return _request(
            job,
            call,
            scenes,
            fingerprint,
            reason=(
                "The proposed change or the scenes being filmed have changed. "
                if description
                else "The proposed voice change or the scenes being filmed have changed. "
            ),
            description=offer_description,
        )
    replies = call.session.messages.filter(
        role=Message.Role.USER,
        pasted_page=False,
        created_at__gt=quoted.finished_at,
        created_at__lt=call.created_at,
    )
    if call.read_up_to is not None:
        replies = replies.filter(seq__lte=call.read_up_to)
    reply = replies.order_by("seq").last()
    if reply is None or confirmation is None or reply.text != confirmation:
        raise Refused(
            "the owner has not confirmed this voice change. Wait for their agreement and pass "
            "their full reply exactly as written."
        )
    if not confirms_offer(job, call, quoted, reply, latest_only=bool(description)):
        if description:
            raise Refused(
                "that reply does not clearly agree to this cast member's proposed change. "
                "Wait for the shop owner's clear agreement to that change."
            )
        raise Refused("that reply does not confirm this voice change. Say which ad you mean.")
    return None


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
    """Whether an approved voice change supersedes work that started before it."""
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
