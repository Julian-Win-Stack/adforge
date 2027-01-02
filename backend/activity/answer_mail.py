"""The email to staff about an answer under a shared video (ticket #2015), seconds after the
tap, so the app owner can write to the shop while it is looking. One per answer, and
another only when the viewer changes the answer or sends text: each answer keeps what staff were
told (`SharedAnswer.mailed_answer`, `mailed_text`)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

from accounts.emails import send_to_staff
from chat.models import Session, SharedVideo
from jobs.models import Job, Product

from . import mailed_video, stuck_alerts, timeline
from .models import Row, SharedAnswer

if TYPE_CHECKING:
    from outreach.models import OutreachThread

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
        video = mailed_video.of(answer.shared_video.attachment)
        send_to_staff(subject=subject, lines=lines, video=video)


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
    from outreach import chats  # The outreach app reads this one.

    link = answer.shared_video
    session = link.attachment.message.session
    base = settings.PUBLIC_APP_URL.rstrip("/")
    lines = []
    if before and before != answer.answer:
        lines.append(f"Before, they answered: {SharedAnswer.Answer(before).label}")
    if answer.text and answer.text != told_text:
        lines.append(f"“{answer.text}”")
    rows = list(Row.objects.filter(shared_video=link, viewer=answer.viewer))
    video = timeline.video_name(link.attachment.ad, link.attachment.scene).capitalize()
    downloaded = "yes" if has_downloaded(rows) else "no"
    lines.append(f"{video}: {watched(rows)}. Downloaded: {downloaded}.")
    thread = chats.thread_of_link(link)
    if thread and thread.open_url:
        lines.append(f"Open thread: {thread.open_url}")
    lines.append(f"Open the chat: {base}/chats/{session.pk}")
    lines.append(f"Activity: {base}/activity")
    return f"{shop_name(link, thread)} answered: {SharedAnswer.Answer(answer.answer).label}", lines


def shop_name(link: SharedVideo, thread: OutreachThread | None) -> str:
    """The shop of the link's email thread, else the product's shop, else the product, else the
    session's, on one short line."""
    if thread:
        return stuck_alerts.cut(str(thread), _NAME_LIMIT)
    session = link.attachment.message.session
    ads = Job.with_dropped.filter(session=session, number=link.attachment.ad or 1)
    product = next((job.product for job in ads.select_related("product")), None)
    return name_without_thread(session, product)


def name_without_thread(session: Session, product: Product | None) -> str:
    name = (product and (product.brand or product.product_name)) or session.name or "A shop"
    return stuck_alerts.cut(name, _NAME_LIMIT)


def watched(rows: Iterable[Row]) -> str:
    """ "watched 2 times, to the end", from what one viewer did on a link."""
    plays = [row.details for row in rows if timeline.shared_and_played(row)]
    if not plays:
        return "no play recorded"
    times = "1 time" if len(plays) == 1 else f"{len(plays)} times"
    if any(said.get("ended") for said in plays):
        return f"watched {times}, to the end"
    furthest = max(plays, key=lambda said: said.get("furthest") or 0.0)
    return f"watched {times}, to {timeline.played_to(furthest)}"


def has_downloaded(rows: Iterable[Row]) -> bool:
    return any(row.kind == Row.Kind.SHARED_DOWNLOAD for row in rows)
