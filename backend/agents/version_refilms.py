"""Get consent before refilming an earlier version with the current voice or presenter."""

import json

from chat import messages
from chat.models import Message
from jobs import work
from jobs.models import Scene

from . import producer_history
from .ad_approvals import REFILM_OFFER as PREFIX
from .ad_approvals import confirms_offer, named_offer
from .loop import Refused
from .models import ToolCall


def consent(
    scene: Scene,
    version: work.Version,
    call: ToolCall,
    approval: int | None,
    confirmation: str | None,
) -> str | None:
    assert version.clip is not None
    offer = work.version_refilm_offer(scene, version)
    proposal = {
        "scene": scene.pk,
        "clip": version.clip.pk,
        "offer": offer,
    }
    if approval is None:
        question = named_offer(scene.job, offer)
        if not call.session.messages.filter(
            role=Message.Role.AGENT, text=question, created_at__gte=call.created_at
        ).exists():
            messages.add(call.session, role=Message.Role.AGENT, text=question)
        return (
            PREFIX
            + json.dumps(proposal)
            + (
                f"\nNothing changed. Wait for the owner's answer. If they agree, call use_version "
                f"with approval={call.pk} and their full reply as confirmation."
            )
        )
    quoted = ToolCall.objects.filter(pk=approval, session=call.session, tool="use_version").first()
    if quoted is None or not quoted.result.startswith(PREFIX):
        raise Refused("Request approval for the refilm first, then wait for the owner's agreement.")
    saved = json.loads(quoted.result.removeprefix(PREFIX).split("\n", 1)[0])
    saved["offer"] = producer_history.approval_question(saved.get("offer", ""))
    if saved != proposal:
        raise Refused("That refilm request has changed. Ask for approval again before filming.")
    replies = call.session.messages.filter(
        role=Message.Role.USER,
        pasted_page=False,
        created_at__gt=quoted.finished_at or quoted.created_at,
        created_at__lt=call.created_at,
    )
    if call.read_up_to is not None:
        replies = replies.filter(seq__lte=call.read_up_to)
    reply = replies.last()
    if reply is None or not confirmation or reply.text != confirmation:
        raise Refused("Wait for the owner's agreement to refilm this version.")
    if not confirms_offer(scene.job, call, quoted, reply):
        raise Refused("that reply does not confirm this refilm. Say which ad you mean.")
    return None
