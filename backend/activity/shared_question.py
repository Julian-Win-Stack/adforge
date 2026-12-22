"""The question under a shared video (ticket #2015): "Julian here. I made this for you. Is it
good enough to post?". It is asked of whoever opens a link made from a staff account's session,
never of staff themselves. Each viewer's answer is kept against the link, with what they type
under it; they may change it later. Staff hear of it by email (activity/answer_mail.py)."""

from typing import Any

from django.db import transaction
from django.utils import timezone

from chat.models import SharedVideo

from .models import Row, SharedAnswer

TEXT_LIMIT = 2000


def asks(link: SharedVideo) -> bool:
    """Whether the link's page asks: its session is a staff account's. A session from before
    accounts has no owner, so there the link's maker says."""
    owner = link.attachment.message.session.owner or link.made_by
    return owner is not None and owner.is_staff


def shop_link(link: SharedVideo) -> str | None:
    """The shop's own link, which the page's two buttons open. None until shops have one
    (spec #2012); the page then shows no button."""
    return None


def state(link: SharedVideo, viewer: str) -> dict[str, Any]:
    """What the watch page needs to ask this viewer, or to show what they answered.
    `seen_before`: they played the video or answered already, so an opening page asks at once."""
    kept = SharedAnswer.objects.filter(shared_video=link, viewer=viewer).first() if viewer else None
    return {
        "answer": kept.answer if kept else None,
        "text_sent": kept is not None and kept.text_sent_at is not None,
        "shop_link": shop_link(link),
        "seen_before": kept is not None
        or bool(viewer)
        and Row.objects.filter(
            shared_video=link, viewer=viewer, kind=Row.Kind.SHARED_PLAY
        ).exists(),
    }


def save(
    link: SharedVideo, viewer: str, answer: SharedAnswer.Answer, text: str | None = None
) -> tuple[SharedAnswer, bool]:
    """Keeps the viewer's tap, and with `text` what they sent under it. A
    different answer replaces the earlier one and its text, and takes text again; under one answer the first
    text stands. Gives the answer kept and whether anything new was."""
    # The database takes neither a NUL nor half an emoji.
    words = (text or "").replace("\x00", "").encode(errors="ignore").decode()
    words = words.strip()[:TEXT_LIMIT]
    with transaction.atomic():
        _, new = SharedAnswer.objects.get_or_create(
            shared_video=link, viewer=viewer, defaults={"answer": answer}
        )
        kept = SharedAnswer.objects.select_for_update().get(shared_video=link, viewer=viewer)
        if kept.answer != answer:
            kept.answer = answer
            kept.answered_at = timezone.now()
            # Words said about the earlier answer are not about this one.
            kept.text = kept.mailed_text = ""
            kept.text_sent_at = None
            new = True
        if words and kept.text_sent_at is None:
            kept.text = words
            kept.text_sent_at = timezone.now()
            new = True
        if new:
            kept.save()
    return kept, new
