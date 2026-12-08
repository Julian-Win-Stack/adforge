"""The owner's optional check of one clip, kept apart from the model's verdict."""

from typing import Any

from . import card_versions, notices
from .models import Job, ProducedItem, Scene


def choice(clip: ProducedItem) -> str | None:
    """The owner's choice, or None while this clip has not been checked."""
    chosen = (clip.ruling or {}).get("owner_check", {}).get("choice")
    return chosen if isinstance(chosen, str) else None


def can_check(clip: ProducedItem) -> bool:
    """Only a shown clip whose check was unsure or unavailable needs an owner check."""
    assert clip.scene is not None
    version = next((one for one in card_versions.shown(clip.scene) if one.clip.pk == clip.pk), None)
    return version is not None and (
        version.verdict == "unsure" or (version.verdict == "not_checked" and asked_to_watch(clip))
    )


def asked_to_watch(clip: ProducedItem) -> bool:
    """Whether the clip judge left `clip` for the owner to judge (notices.ask_to_watch). Old
    clips were asked about in a chat line linked to the clip instead."""
    return bool((clip.ruling or {}).get(notices.LEFT_TO_OWNER)) or clip.watch_notices.exists()


def record(clip: ProducedItem, chosen: str, words: str, *, message_id: int | None) -> None:
    """Keep the owner's choice and the optional normal note that started its fix."""
    clip.ruling = {
        **(clip.ruling or {}),
        "owner_check": {"choice": chosen, "note": words, "message": message_id},
    }
    clip.save(update_fields=["ruling"])


def reason(clip: ProducedItem) -> str:
    """What the judge could not see, including refused frames."""
    ruling = clip.ruling or {}
    reasons = [ruling.get("cannot_tell"), ruling.get("detail_not_shown")]
    reasons += [
        answer.get("references_never_show")
        for answer in ruling.get("answers", {}).get("product", [])
        if answer and answer.get("verdict") == "unsure"
    ]
    if ruling.get("refused_frames"):
        reasons.append("The safety filter blocked some of the clip's frames.")
    return (
        "; ".join(dict.fromkeys(str(one).strip() for one in reasons if one))
        or "The clip could not be checked."
    )


def note(clip: ProducedItem, words: str) -> str:
    """A normal scene note carrying the owner's choice, judge's uncertainty and own words."""
    assert clip.scene is not None
    job = clip.scene.job
    named = (
        f"Ad {job.number}, scene {clip.scene.number}"
        if job.session_id
        and Job.objects.filter(session_id=job.session_id).exclude(pk=job.pk).exists()
        else f"Scene {clip.scene.number}"
    )
    text = f"{named}: This clip looks wrong. The judge could not check: {reason(clip)}"
    return text + (f"\nOwner note: {words}" if words else "")


def context_for(scene: Scene, quotes: list[dict[str, Any]]) -> str:
    """Keep all three facts with a run even when its producer quotes only part of the note."""
    message_ids = [quote["message_id"] for quote in quotes if "message_id" in quote]
    if not message_ids:
        return ""
    clips = scene.produced.filter(ruling__owner_check__message__in=message_ids)
    return "\n".join(
        note(clip, (clip.ruling or {})["owner_check"]["note"])
        for clip in clips
        if choice(clip) == "wrong"
    )
