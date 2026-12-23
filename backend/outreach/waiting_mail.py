"""The email that tells staff emails wait on To send (ticket #2021). One for each batch of new
rows, listing every row that waits; none while nothing new came."""

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db.models import Max
from django.utils import timezone

from accounts.emails import send_to_staff
from activity.models import Mailed

from . import chats, drafts
from .models import Draft, OutreachThread

TOLD = "to_send"
# A batch is over once no row came for QUIET, or its first is LONGEST old.
QUIET = timedelta(minutes=2)
LONGEST = timedelta(minutes=10)
# Drafts made together are written a few at a time. They are one batch, so the email waits for the
# last of them, but never longer than this since the first row or the last email.
WORDS_TAKE = timedelta(hours=1)

_WHY = {
    Draft.Kind.VIDEO_READY: "video ready",
    Draft.Kind.UNCLEAR_REPLY: "reply needs you",
    Draft.Kind.FOLLOW_UP: "no answer for 3 days",
    Draft.Kind.VIDEO_OWED: "video owed",
}


@dataclass(frozen=True)
class _Waiting:
    key: str
    came_at: datetime
    line: str
    # An email Julian can read and send, unlike a question or a video owed.
    is_draft: bool = True
    # He made it himself a moment ago, by picking whose ads go in.
    is_news: bool = True


def send_due() -> None:
    now = timezone.now()
    waiting = [*_questions(), *_drafts()]
    told = set(
        Mailed.objects.filter(kind=TOLD, key__in=[one.key for one in waiting]).values_list(
            "key", flat=True
        )
    )
    new = [one for one in waiting if one.is_news and one.key not in told]
    if not new:
        return
    came = [one.came_at for one in new]
    if _is_writing():
        last = Mailed.objects.filter(kind=TOLD).aggregate(at=Max("at"))["at"]
        if max(min(came), last or min(came)) > now - WORDS_TAKE:
            return
    elif max(came) > now - QUIET and min(came) > now - LONGEST:
        return
    # Marked first, so that nothing that goes wrong tells of a row twice.
    sending = settings.ACTIVITY_ALERTS
    Mailed.objects.bulk_create(
        [Mailed(user=None, kind=TOLD, key=one.key, sent=sending) for one in waiting],
        ignore_conflicts=True,
    )
    if sending:
        subject, lines = _write(waiting)
        send_to_staff(subject=subject, lines=lines)


def _is_writing() -> bool:
    """Whether a new draft still waits for its words."""
    ids = drafts.due().filter(picked=False).values_list("pk", flat=True)
    keys = {f"draft-{pk}" for pk in ids}
    told = Mailed.objects.filter(kind=TOLD, key__in=keys).values_list("key", flat=True)
    return bool(keys - set(told))


def _write(waiting: list[_Waiting]) -> tuple[str, list[str]]:
    many = len(waiting)
    if all(one.is_draft for one in waiting):
        subject = "1 draft is ready to send" if many == 1 else f"{many} drafts are ready to send"
    else:
        subject = "1 shop waits on To send" if many == 1 else f"{many} rows wait on To send"
    address = f"{settings.PUBLIC_APP_URL.rstrip('/')}/to-send"
    return subject, [*(one.line for one in waiting), f"Open To send: {address}"]


def _line(thread: OutreachThread, why: str) -> str:
    return f"{' '.join(str(thread).split())} · {why}"


def _drafts() -> list[_Waiting]:
    """The drafts that are written, and not on their way to the shop."""
    return [
        _Waiting(
            key=f"draft-{draft.pk}",
            came_at=draft.made_at,
            line=_line(draft.thread, _WHY[Draft.Kind(draft.kind)]),
            is_draft=draft.kind != Draft.Kind.VIDEO_OWED and not draft.problem,
            is_news=not draft.picked,
        )
        for draft in Draft.objects.filter(state=Draft.State.WAITING, write_due_since=None)
        .select_related("thread")
        .order_by("-made_at", "-pk")
        if draft.send_began_at is None or draft.send_problem
    ]


def _questions() -> list[_Waiting]:
    found = []
    for thread, asked in drafts.to_ask(chats.Shops()):
        chosen_from = " ".join(sorted(str(one.session.pk) for one in asked))
        # The question came when the last of its chats was marked Ready to send.
        marked = [one.session.staff_note.updated_at for one in asked]
        found.append(
            _Waiting(
                key=f"pick-{thread.pk}-{hashlib.sha256(chosen_from.encode()).hexdigest()[:16]}",
                came_at=max(marked),
                line=_line(thread, "pick the ads"),
                is_draft=False,
            )
        )
    return found
