"""Match a shop owner's reply to one of the offers posted in their chat."""

import json
import re
from uuid import UUID

from django.db.models import Q

from chat.models import Message
from jobs.models import Job

from .models import ToolCall

VOICE_OFFER = "voice-change-quote:v1 "
REFILM_OFFER = "version-refilm-quote:v1 "
VOICE_CHANGED = "voice-change-applied:v1 "
VERSION_RESTORED = "is restored for the agreed refilm."
_AGREES = re.compile(
    r"^(?:for ad #?[0-9]+[, ]+)?"
    r"(?:yes|yep|yeah|sure|absolutely|ok(?:ay)?|approved|go ahead|please go ahead|"
    r"please do|please proceed|"
    r"i (?:agree|approve|consent))\b",
    re.IGNORECASE,
)
_QUALIFIES = re.compile(
    r"\b(?:no|not|don['’]t|wait|unless|but|maybe|later|instead)\b", re.IGNORECASE
)


def voice_change_checkpoint(*, voice_changed: bool) -> str:
    """Encode both the persisted result prefix and the lookup for an actual voice change."""
    return VOICE_CHANGED + json.dumps({"voice_changed": voice_changed}) + "\n"


def _several_ads(job: Job) -> bool:
    return job.session is not None and job.session.jobs.exclude(pk=job.pk).exists()


def named_offer(job: Job, question: str) -> str:
    """Name the ad on the offer when there are several in the chat."""
    return f"For ad {job.number}. {question}" if _several_ads(job) else question


def confirms_offer(
    job: Job, call: ToolCall, quoted: ToolCall, reply: Message, *, latest_only: bool = False
) -> bool:
    """An exact reply can accept the latest outstanding offer for just one ad."""
    if not latest_only and not _several_ads(job):
        return True
    if latest_only and (
        not _AGREES.match(reply.text.strip()) or _QUALIFIES.search(reply.text) or "?" in reply.text
    ):
        return False
    if call.read_up_to is not None and reply.seq > call.read_up_to:
        return False

    ads_named = {
        number.lstrip("0") or "0"
        for number in re.findall(r"\bad\s*#?\s*([0-9]+)\b", reply.text, re.IGNORECASE)
    }
    outstanding = _outstanding_at(reply)
    if ads_named:
        return ads_named == {str(job.number)} and outstanding.get(job.pk) == quoted.pk
    return len(outstanding) == 1 and outstanding.get(job.pk) == quoted.pk


def _outstanding_at(reply: Message) -> dict[UUID, int]:
    """Use the offer shown most recently for each ad, as of this owner reply."""
    prior = reply.session.tool_calls.filter(
        agent="producer", job__isnull=False, finished_at__lt=reply.created_at
    )
    offered = prior.filter(
        Q(tool="remake_person", result__startswith=VOICE_OFFER)
        | Q(tool="use_version", result__startswith=REFILM_OFFER)
    ).order_by("-finished_at", "-pk")
    latest: dict[UUID, int] = {}
    for job, offer in offered.values_list("job_id", "pk"):
        if job is not None:
            latest.setdefault(job, offer)

    applied = prior.filter(
        Q(
            tool="remake_person",
            result__startswith=voice_change_checkpoint(voice_changed=True),
        )
        | Q(tool="remake_person", arguments__has_key="name", result__startswith=VOICE_CHANGED)
        | Q(tool="use_version", result__contains=VERSION_RESTORED)
    )
    for job, arguments in applied.values_list("job_id", "arguments"):
        approval = arguments.get("approval", arguments.get("cost_quote"))
        if job is not None and approval is not None and latest.get(job) == approval:
            del latest[job]
    return latest
