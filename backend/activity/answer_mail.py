"""The email to staff about an answer under a shared video (ticket #2015), seconds after the
tap, so the app owner can write to the shop while it is looking. One per answer, and
another only when the viewer changes the answer or sends text: each answer keeps what staff were
told (`SharedAnswer.mailed_answer`, `mailed_text`)."""

from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

from accounts.emails import send_to_staff
from chat.models import SharedVideo
from jobs.models import Job

from . import timeline
from .models import Row, SharedAnswer

# The watch page reports its plays up to 5 s late (frontend/src/pageSeen.ts:FLUSH_MS); the
# email waits for the one that just ended.
WAIT_SECONDS = 8
# An answer whose queued email was lost is mailed by the minute check once it is this old, and
# never when it is older than LOOK_BACK.
MISSED_AFTER = timedelta(minutes=2)
LOOK_BACK = timedelta(hours=24)
_NAME_LIMIT = 60


def queue(answer: SharedAnswer) -> None:
    """Sends the email in a few seconds. A queue that is down never fails the viewer's tap."""
    from .tasks import mail_staff_shared_answer

    transaction.on_commit(
        lambda: mail_staff_shared_answer.apply_async((answer.pk,), countdown=WAIT_SECONDS),
        robust=True,
    )


def send(answer_id: int) -> None:
    """Emails staff what the viewer said that they were not told yet, if anything. What is
    told is marked first, so a second worker or a retry never tells it again."""
    with transaction.atomic():
        answer = SharedAnswer.objects.select_for_update().filter(pk=answer_id).first()
        if answer is None or (answer.answer, answer.text) == (
            answer.mailed_answer,
            answer.mailed_text,
        ):
            return
        before, told_text = answer.mailed_answer, answer.mailed_text
        answer.mailed_answer, answer.mailed_text = answer.answer, answer.text
        answer.save(update_fields=["mailed_answer", "mailed_text"])
    if settings.ACTIVITY_ALERTS:
        subject, lines = _write(answer, before, told_text)
        send_to_staff(subject=subject, lines=lines)


def send_missed(*, now: datetime | None = None) -> None:
    """Every minute: what was said in the last day and never told."""
    now = now or timezone.now()
    said = Greatest("answered_at", Coalesce("text_sent_at", "answered_at"))
    missed = (
        SharedAnswer.objects.annotate(said_at=said)
        .filter(said_at__gt=now - LOOK_BACK, said_at__lte=now - MISSED_AFTER)
        .exclude(mailed_answer=F("answer"), mailed_text=F("text"))
    )
    for pk in missed.values_list("pk", flat=True):
        send(pk)


def _write(answer: SharedAnswer, before: str, told_text: str) -> tuple[str, list[str]]:
    link = answer.shared_video
    session = link.attachment.message.session
    base = settings.PUBLIC_APP_URL.rstrip("/")
    lines = []
    if before and before != answer.answer:
        lines.append(f"Before, they answered: {SharedAnswer.Answer(before).label}")
    if answer.text != told_text:
        lines.append(f"“{answer.text}”")
    lines.append(_watched(answer))
    thread = _thread_link(link)
    if thread:
        lines.append(f"Open thread: {thread}")
    lines.append(f"Open the chat: {base}/chats/{session.pk}")
    lines.append(f"Activity: {base}/activity")
    return f"{_name(link)} answered: {SharedAnswer.Answer(answer.answer).label}", lines


def _thread_link(link: SharedVideo) -> str | None:
    """The shop's email thread. None until sessions are matched to one (spec #2012)."""
    return None


def _name(link: SharedVideo) -> str:
    """The shop's name, else the product's, else the session's, on one short line."""
    session = link.attachment.message.session
    ads = Job.with_dropped.filter(session=session, number=link.attachment.ad or 1)
    product = next((job.product for job in ads.select_related("product")), None)
    name = (product and (product.brand or product.product_name)) or session.name or "A shop"
    name = " ".join(name.split())
    return name if len(name) <= _NAME_LIMIT else name[: _NAME_LIMIT - 1].rstrip() + "…"


def _watched(answer: SharedAnswer) -> str:
    """ "Ad 2: watched 2 times, to the end. Downloaded: no." for the one who answered."""
    link = answer.shared_video
    rows = Row.objects.filter(shared_video=link, viewer=answer.viewer)
    plays = [row.details for row in rows.filter(kind=Row.Kind.SHARED_PLAY)]
    if not plays:
        watched = "no play recorded"
    else:
        times = "1 time" if len(plays) == 1 else f"{len(plays)} times"
        if any(said.get("ended") for said in plays):
            how_far = "to the end"
        else:
            furthest = max(plays, key=lambda said: said.get("furthest") or 0.0)
            how_far = f"to {timeline.played_to(furthest)}"
        watched = f"watched {times}, {how_far}"
    downloaded = rows.filter(kind=Row.Kind.SHARED_DOWNLOAD).exists()
    video = timeline.video_name(link.attachment.ad, link.attachment.scene).capitalize()
    return f"{video}: {watched}. Downloaded: {'yes' if downloaded else 'no'}."
