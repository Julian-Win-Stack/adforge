"""Watch emails (spec #1971, ticket #1973): one email to staff shortly after someone plays a
shared video, downloads it, presses play and it never starts, or it fails to load, so the app
owner can write to the shop while it is looking. An open alone never mails: link scanners
open links too. Nothing a shop or viewer sees changes.

`send_due` runs every minute from Celery beat (activity/tasks.py). Per chat, the rows not yet
mailed are due once the viewer went quiet (QUIET since the chat's newest shared row) or the
oldest waited LONGEST. One email lists them all, grouped by person; an `activity.Mailed` row
keyed by the chat and the newest row listed makes it go once, and the next email lists only
rows after it. Staff's own rows (This was me, staff viewer ids) never count."""

import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.emails import send_to_staff
from chat.models import Session

from . import staff_looks, timeline
from .models import Mailed, Row

logger = logging.getLogger(__name__)

WATCHED = "watched"
# The row that says the first run is done: before it, every row already there was marked
# without sending, so nothing from before the ship goes out.
_FIRST_RUN = "watched_first_run"
# At most this many watch emails a Pacific day, counted apart from the stuck alerts' cap.
DAILY_CAP = 20
# Due when the chat's newest shared row is this old (the viewer went quiet, so how far they
# got is final), or the oldest unmailed one is LONGEST old.
QUIET = timedelta(minutes=2)
LONGEST = timedelta(minutes=10)
# A row older than this when found is never mailed.
LOOK_BACK = timedelta(hours=24)
# What mails; an open alone never does.
MAILED_KINDS = (
    Row.Kind.SHARED_PLAY,
    Row.Kind.SHARED_DOWNLOAD,
    Row.Kind.SHARED_PRESSED,
    Row.Kind.SHARED_FAILED,
)
_SUBJECT_NAME = 60


def send_due(*, now: datetime | None = None) -> None:
    """Mails staff one email for each chat whose watch rows are due. On the first run every
    row already there is only marked."""
    now = now or timezone.now()
    first_run = _claim(_FIRST_RUN, "", sent=False, now=now)
    for chat, rows, newest in _due(now, every=first_run):
        key = f"{chat.pk}:{newest}"
        if first_run:
            _claim(WATCHED, key, sent=False, now=now)
            continue
        if rows:
            _send(chat, rows, key, now)


def _mailed_up_to() -> dict[uuid.UUID, int]:
    """The newest row each chat's last watch email listed (or marked)."""
    up_to: dict[uuid.UUID, int] = {}
    for key in Mailed.objects.filter(kind=WATCHED).values_list("key", flat=True):
        chat, _, newest = key.partition(":")
        try:
            found, pk = uuid.UUID(chat), int(newest)
        except ValueError:
            continue
        up_to[found] = max(up_to.get(found, 0), pk)
    return up_to


def _due(now: datetime, *, every: bool = False) -> list[tuple[Session, list[Row], int]]:
    """Each chat with watch rows not yet mailed that are due (with `every`, due or not): the
    chat, the rows to list (staff's own and presses that did start left out) and the newest
    row read."""
    up_to = _mailed_up_to()
    recent = list(
        Row.objects.filter(
            kind__in=timeline.SHARED_KINDS,
            shared_video__isnull=False,
            session__isnull=False,
            session__deleted_at__isnull=True,
            at__gt=now - LOOK_BACK,
            at__lte=now,
        )
        .select_related("session__owner", "shared_video__attachment")
        .order_by("at", "pk")
    )
    viewers = staff_looks.staff_viewers()
    by_chat: dict[uuid.UUID, list[Row]] = defaultdict(list)
    for row in recent:
        if staff_looks.counts(row, viewers):
            by_chat[row.session_id].append(row)  # type: ignore[index]
    found = []
    for chat_id, rows in by_chat.items():
        after = up_to.get(chat_id, 0)
        waiting = [row for row in rows if row.kind in MAILED_KINDS and row.pk > after]
        if not waiting:
            continue
        played = timeline.started(rows)
        listed = [
            row
            for row in waiting
            if row.kind != Row.Kind.SHARED_PRESSED or timeline.never_started(row, played)
        ]
        quiet = max(row.at for row in rows) <= now - QUIET
        waited = bool(listed) and min(row.at for row in listed) <= now - LONGEST
        if quiet or waited or every:
            found.append((rows[0].session, listed, max(row.pk for row in waiting)))
    return found  # type: ignore[return-value]


def _claim(kind: str, key: str, *, sent: bool, now: datetime) -> bool:
    try:
        with transaction.atomic():
            Mailed.objects.create(user=None, kind=kind, key=key[:80], sent=sent, at=now)
    except IntegrityError:
        return False
    return True


def sent_today(now: datetime) -> int:
    """How many watch emails went since Pacific midnight."""
    local = now.astimezone(timeline.PACIFIC)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return Mailed.objects.filter(kind=WATCHED, sent=True, at__gte=midnight, at__lte=now).count()


def _send(chat: Session, rows: list[Row], key: str, now: datetime) -> None:
    """Emails staff about the chat's rows, once. With ACTIVITY_ALERTS off, or once DAILY_CAP
    went today, it is marked as not sent and never goes later."""
    if not settings.ACTIVITY_ALERTS:
        _claim(WATCHED, key, sent=False, now=now)
        return
    subject, lines = write(chat, rows)
    if sent_today(now) >= DAILY_CAP:
        if _claim(WATCHED, key, sent=False, now=now):
            logger.error("Today's %s watch emails went already; not sent: %s", DAILY_CAP, subject)
        return
    if _claim(WATCHED, key, sent=True, now=now):
        send_to_staff(subject=subject, lines=lines)


def write(chat: Session, rows: list[Row]) -> tuple[str, list[str]]:
    """The email: per person, oldest first, each row's Pacific time, ad and what happened;
    then the chat's and the Activity page's links."""
    base = settings.PUBLIC_APP_URL.rstrip("/")
    name = " ".join((chat.name or "New chat").split())
    if len(name) > _SUBJECT_NAME:
        name = name[: _SUBJECT_NAME - 1].rstrip() + "…"
    viewers = staff_looks.staff_viewers()
    everything = [
        row
        for row in Row.objects.filter(
            session=chat, kind__in=timeline.SHARED_KINDS, shared_video__isnull=False
        ).order_by("at", "pk")
        if staff_looks.counts(row, viewers)
    ]
    numbers = timeline.person_numbers(everything)
    first_seen: dict[str, datetime] = {}
    for row in everything:
        if row.viewer:
            first_seen.setdefault(row.viewer, row.at)
    groups: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        groups[row.viewer].append(row)
    lines = [f"Someone watched the ads you shared in the chat “{name}”:"]
    ordered = sorted(groups.items(), key=lambda item: (item[1][0].at, item[1][0].pk))
    for viewer, listed in ordered:
        who = timeline.person_name(listed[0], numbers) or "Someone"
        if viewer and viewer in first_seen and first_seen[viewer] < listed[0].at - timeline.AWAY:
            visit = f"came back, first opened {timeline.pacific(first_seen[viewer])}"
        elif viewer:
            visit = "first visit"
        else:
            visit = "no viewer id"
        said = listed[-1].details
        on = f", on a {said['device']} in {said.get('browser')}" if said.get("device") else ""
        lines.append(f"{who} ({visit}){on}:")
        for row in listed:
            link = row.shared_video
            ad = (
                timeline.video_name(link.attachment.ad, link.attachment.scene)
                if link
                else "a video"
            )
            lines.append(
                f"{timeline.pacific(row.at)}: {ad.capitalize()}, "
                f"{timeline.shared_words(row, to_the_end=True)}"
            )
    lines.append(f"The chat: {base}/chats/{chat.pk}")
    lines.append(f"Activity: {base}/activity")
    return f"Watched: {name}", lines
