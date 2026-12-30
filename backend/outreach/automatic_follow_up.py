"""The follow-up AdForge sends by itself to a shop that went silent after its video (spec #2174,
ADR 0070): one per shop, ever, with fixed words and one letter to answer. Every rule is decided in
code: silence.py says who is silent and since when, this module when the email may go, and sends
it. It is kept as a Draft, marked before it goes, so a shop never gets a second one, by itself or
from To send."""

import logging
import random
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from accounts import founding_offer
from activity import timeline

from . import chats, drafts, mailboxes, shop_time, silence, sorting, writing
from .errors import MailboxDown, NotSent
from .models import (
    AutomaticAd,
    Draft,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    WrongLink,
)

logger = logging.getLogger(__name__)

# Julian's rule for every inbox, everything it sends counted, by his own day.
MOST_A_DAY = 30
# One inbox sends its follow-ups 8 to 15 minutes apart, so that they don't go out as a pile.
_LEAST_APART, _MORE_APART = 8, 8
# How many shops are read in their mailboxes in one round: Instantly allows 20 reads a minute.
_READ_A_ROUND = 4


def send_due() -> None:
    """Send the follow-ups that may go now. The rest stay due for the next round."""
    if OutreachSettings.current().automatic_follow_ups_on_since is None:
        return
    if mailboxes.connected_gmail().filter(all_searched_at=None).exists():
        return  # A shop may have said no in a thread not taken in yet.
    silent = silence.maybe_silent(silence.AFTER_WATCHING)
    threads = list(OutreachThread.objects.select_related("mailbox").filter(pk__in=silent))
    # So that shops whose mailbox fails don't take every round's places.
    random.shuffle(threads)
    shops = chats.Shops()
    read = 0
    full: set[str] = set()
    for thread in threads:
        if read == _READ_A_ROUND:
            return
        if thread.inbox.lower() in full or _keeps(thread, shops):
            continue
        read += 1
        try:
            if _read_again(thread, full) and not _keeps(thread, shops):
                _send(thread)
        except MailboxDown as error:
            logger.warning("The follow-up of thread %s waits: %s", thread.pk, error)
        except Exception as error:  # One shop's trouble never holds up the others.
            # Not the error's own words: they can hold the shop's.
            logger.error("The follow-up of thread %s waits (%s)", thread.pk, type(error).__name__)


def _keeps(thread: OutreachThread, shops: chats.Shops) -> str:
    """What keeps this shop's follow-up from going now, or "". Most is asked again next round;
    a shop kept too long goes to To send (drafts.py:_keep_follow_up)."""
    video = silence.unanswered_video(thread, silence.AFTER_WATCHING)
    if video is None:
        return "the shop is not silent, or had its follow-up"
    if not silence.goes_by_itself(video):
        return "its video was emailed before the switch came on, or isn't ours"
    now = timezone.now()
    if now < silence.due_by_itself(video)[0]:
        return "it is not due yet"
    if silence.is_too_late_by_itself(video):
        return "it waits on To send"
    if drafts.said_no(thread):
        return "the shop said no"
    if why := silence.wants_no_follow_up(thread):
        return why
    of_shop = silence.same_shop(thread)
    if drafts.being_read(of_shop):
        return "an email of the shop's is not sorted yet"
    if not silence.is_followed(thread):
        return "a mailbox of the shop's isn't read"
    if _another_email_comes(thread, video, shops):
        return "another email to the shop waits"
    if _wrote_lately(thread, now):
        return "its inbox sent an email just now"
    if not shop_time.is_open(thread, now):
        return "it is not daytime at the shop"
    return ""


def _another_email_comes(
    thread: OutreachThread, video: OutreachMessage, shops: chats.Shops
) -> bool:
    """Whether Julian has something else to send or to decide for this shop first: an email on To
    send, a video being made, or the video email had another shop's link in it."""
    making = AutomaticAd.under_way()
    return (
        drafts.email_waits(thread)
        or drafts.is_asked_about(thread, shops)
        or (making.exists() and making.filter(thread__in=shops.same_shop(thread)).exists())
        or WrongLink.objects.filter(message=video, dismissed_at=None).exists()
    )


def _sent_from(inbox: str, since: datetime) -> list[datetime]:
    """When the emails we know of went out from this inbox, the oldest first."""
    sent = OutreachMessage.objects.filter(
        thread__inbox__iexact=inbox, sender=OutreachMessage.Sender.JULIAN, at__gte=since
    )
    return list(sent.order_by("at").values_list("at", flat=True))


def _wrote_lately(thread: OutreachThread, now: datetime) -> bool:
    apart = timedelta(minutes=_LEAST_APART + thread.pk % _MORE_APART)
    return bool(_sent_from(thread.inbox, now - apart))


def _read_again(thread: OutreachThread, full: set[str]) -> bool:
    """Take in what the shop's threads hold now, and say if its inbox may send one more today."""
    for one in silence.same_shop(thread).select_related("mailbox"):
        mailboxes.refresh(one)
    thread.refresh_from_db()
    today = (
        timezone.now()
        .astimezone(timeline.PACIFIC)
        .replace(hour=0, minute=0, second=0, microsecond=0)
    )
    # Gmail's search learns of an email a little after it went.
    sent = max(mailboxes.sent_since(thread, today), len(_sent_from(thread.inbox, today)))
    if sent >= MOST_A_DAY:
        full.add(thread.inbox.lower())
        logger.info("Inbox of thread %s sent its emails for today", thread.pk)
    return sent < MOST_A_DAY


def _send(thread: OutreachThread) -> None:
    draft = _marked(thread)
    if draft is None:
        return
    try:
        answered = sorting.shown_replies([thread]).get(thread.pk)
        mailboxes.reply(thread, draft.text, to=answered)
    except NotSent as error:
        if error.may_have_gone:
            drafts.stopped(draft, drafts.unsure(error))
        else:
            logger.warning("The follow-up of thread %s didn't go: %s", thread.pk, error)
            draft.delete()
        return
    except Exception:
        drafts.stopped(draft)
        raise
    drafts.went(draft, draft.text, None)


def _marked(thread: OutreachThread) -> Draft | None:
    """The follow-up, kept as being sent before it goes, so that nothing that goes wrong can send
    it twice. None when that changed since we looked."""
    with transaction.atomic():
        locked = drafts.locked(thread.pk)
        if locked is None or drafts.said_no(locked) or drafts.email_waits(locked):
            return None
        video = silence.unanswered_video(locked, silence.AFTER_WATCHING)
        if video is None or not silence.goes_by_itself(video):
            return None
        text = writing.automatic_follow_up(
            watched=silence.due_by_itself(video)[1],
            several=silence.several_videos(locked),
            price=founding_offer.current().price,
        )
        now = timezone.now()
        return Draft.objects.create(
            thread=locked,
            kind=Draft.Kind.FOLLOW_UP,
            automatic=True,
            text=text,
            written_at=now,
            last_message=video,
            send_began_at=now,
            sends=[{"text": text, "at": now.isoformat()}],
        )
