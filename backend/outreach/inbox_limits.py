"""Room for the follow-ups in an Instantly inbox. A follow-up can go from one inbox only, the one
the shop knows, while a cold email can go from any, so follow-ups come first (Julian, Dec 30 2026).
Instantly's daily limit of an inbox counts only its campaigns' emails: it is lowered for the day to
what the follow-ups leave, and put back after it.

The old limit is kept in our database before Instantly is asked, so that it comes back also after a
crash, a deploy or an answer that never came. A limit Julian changed meanwhile is his, and stays."""

import logging
from datetime import date, timedelta

from django.utils import timezone

from adforge import monitoring

from . import instantly
from .errors import MailboxDown
from .models import LoweredInbox

logger = logging.getLogger(__name__)

# An old limit that is still not back so long after its day is told to the developer.
_TOLD_AFTER = timedelta(days=1)


def lower(inbox: str, to: int, day: date) -> int | None:
    """Give the inbox's campaigns at most this limit for the day. Returns the one they have now,
    None for none: higher than `to` when Julian changed it today or Instantly refused the change.
    Raises errors.MailboxDown."""
    to = max(1, to)
    now = instantly.campaign_limit(inbox)
    if now is not None and now <= to:
        return now
    lowered = LoweredInbox.objects.filter(inbox=inbox).first()
    if lowered is None:
        lowered = LoweredInbox(inbox=inbox, day=day, usual=now, limit=now)
    elif not _is_ours(lowered, now):
        return now
    lowered.day, lowered.limit, lowered.asked_for = day, now, to
    lowered.save()
    try:
        instantly.set_campaign_limit(inbox, to)
    except MailboxDown as error:
        monitoring.failed(
            "inbox_limit_not_lowered",
            f"Its follow-ups get only the room its limit leaves. {error}",
            lowered_inbox=lowered.pk,
        )
        return instantly.campaign_limit(inbox)  # The change may have landed all the same.
    lowered.limit, lowered.asked_for = to, None
    lowered.save()
    return to


def put_back(before: date | None = None) -> None:
    """Give every inbox lowered for a day before this one its old limit, or every one. What fails
    is tried again the next time."""
    rows = LoweredInbox.objects.all()
    for lowered in rows if before is None else rows.filter(day__lt=before):
        try:
            now = instantly.campaign_limit(lowered.inbox)
            if now != lowered.usual and _is_ours(lowered, now):
                instantly.set_campaign_limit(lowered.inbox, lowered.usual)
        except instantly.Gone:
            pass  # Removed from Instantly.
        except MailboxDown as error:
            logger.warning("Inbox limit %s is not put back yet: %s", lowered.pk, error)
            if timezone.now().date() > lowered.day + _TOLD_AFTER:
                monitoring.failed(
                    "inbox_limit_not_put_back",
                    "Set the inbox's daily limit in Instantly by hand.",
                    lowered_inbox=lowered.pk,
                )
            continue
        lowered.delete()


def _is_ours(lowered: LoweredInbox, now: int | None) -> bool:
    """Whether the limit is still one of ours, or the old one because ours never got there."""
    return now == lowered.limit or (lowered.asked_for is not None and now == lowered.asked_for)
