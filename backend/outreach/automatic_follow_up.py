"""The follow-up AdForge sends by itself to a shop that went silent after its video (spec #2174,
ADR 0070): one per shop, ever, with fixed words and one letter to answer. Every rule is decided in
code: silence.py says who is silent and since when, this module when the email may go, and sends
it. It is kept as a Draft, marked before it goes, so a shop never gets a second one, by itself or
from To send."""

import logging
import math
import random
from collections import Counter
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from accounts import founding_offer
from activity import timeline

from . import chats, drafts, inbox_limits, mailboxes, shop_time, silence, sorting, writing
from .errors import MailboxDown, NotSent
from .models import (
    AutomaticAd,
    Draft,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    WrongLink,
)

logger = logging.getLogger(__name__)

# Julian's rule for each inbox, everything it sends counted, by his own day (Dec 30 2026).
MOST_A_DAY = {Mailbox.Kind.INSTANTLY: 35, Mailbox.Kind.GMAIL: 30}
# What keeps nearly every shop, too often to log.
_NOT_SILENT, _NOT_DUE = "the shop is not silent, or had its follow-up", "it is not due yet"
# One inbox sends its follow-ups 8 to 15 minutes apart, so that they don't go out as a pile.
_LEAST_APART, _MORE_APART = 8, 8
# How many shops are read in their mailboxes in one round: Instantly allows 20 reads a minute.
_READ_A_ROUND = 4


def send_due() -> None:
    """Send the follow-ups that may go now. The rest stay due for the next round."""
    if OutreachSettings.current().automatic_follow_ups_on_since is None:
        inbox_limits.put_back()
        return
    inbox_limits.put_back(before=_today().date())
    if mailboxes.connected_gmail().filter(all_searched_at=None).exists():
        return  # A shop may have said no in a thread not taken in yet.
    silent = silence.maybe_silent(silence.AFTER_WATCHING)
    shops = chats.Shops()
    threads = [
        thread
        for thread in OutreachThread.objects.select_related("mailbox").filter(pk__in=silent)
        if _goes_today(thread, shops)
    ]
    left = Counter(thread.inbox.lower() for thread in threads)
    _keep_room(threads, left)
    # So that shops whose mailbox fails don't take every round's places.
    random.shuffle(threads)
    read = 0
    full: set[str] = set()
    for thread in threads:
        if read == _READ_A_ROUND:
            return
        inbox = thread.inbox.lower()
        if inbox in full:
            continue
        try:
            if _waits(thread, shops):
                continue
            read += 1
            if not _read_again(thread, shops, left[inbox]):
                full.add(inbox)
            elif not _waits(thread, shops):
                _send(thread, shops)
                left[inbox] -= 1
        except MailboxDown as error:
            logger.warning("The follow-up of thread %s waits: %s", thread.pk, error)
        except Exception as error:  # One shop's trouble never holds up the others.
            # Not the error's own words: they can hold the shop's.
            logger.error("The follow-up of thread %s waits (%s)", thread.pk, type(error).__name__)


def _goes_today(thread: OutreachThread, shops: chats.Shops) -> bool:
    try:
        why = _keeps(thread, shops, by=_today() + timedelta(days=1))
    except Exception as error:
        logger.error("The follow-up of thread %s waits (%s)", thread.pk, type(error).__name__)
        return False
    if why and why not in (_NOT_SILENT, _NOT_DUE):
        logger.info("No follow-up for thread %s now: %s", thread.pk, why)
    return not why


def _keep_room(threads: list[OutreachThread], left: Counter[str]) -> None:
    """Take what today's follow-ups need from their inboxes' campaigns, before those send it."""
    kind = Mailbox.Kind.INSTANTLY
    for inbox in {one.inbox.lower() for one in threads if one.mailbox.kind == kind}:
        gone = Draft.objects.filter(
            automatic=True, thread__inbox__iexact=inbox, send_began_at__gte=_today()
        )
        try:
            _campaigns_limit(inbox, gone.count() + left[inbox])
        except MailboxDown as error:
            logger.warning("No room kept in an inbox with %s follow-ups: %s", left[inbox], error)


def _campaigns_limit(inbox: str, beside: int) -> float:
    """How many emails the inbox's campaigns may send today, once so many others have room."""
    most = MOST_A_DAY[Mailbox.Kind.INSTANTLY]
    limit = inbox_limits.lower(inbox, most - beside, _today().date())
    return math.inf if limit is None else limit


def _of_shop(thread: OutreachThread, shops: chats.Shops) -> QuerySet[OutreachThread]:
    """Every thread with this shop: at the same address, or at another with the same site. A no
    from one address holds for all."""
    return OutreachThread.objects.filter(pk__in=shops.same_shop(thread))


def _waits(thread: OutreachThread, shops: chats.Shops) -> bool:
    """Whether this follow-up, one of today's, has to wait a little."""
    now = timezone.now()
    return bool(
        _keeps(thread, shops, by=now)
        or _wrote_lately(thread, now)
        or not shop_time.is_open(thread, now)
    )


def _keeps(thread: OutreachThread, shops: chats.Shops, by: datetime) -> str:
    """What keeps this shop's follow-up from being due by then, or "". Most is asked again next
    round; a shop kept too long goes to To send (drafts.py:_keep_follow_up)."""
    of_shop = _of_shop(thread, shops)
    video = silence.unanswered_video(thread, silence.AFTER_WATCHING, of_shop)
    if video is None:
        return _NOT_SILENT
    if not silence.goes_by_itself(video):
        return "its video was emailed before the switch came on, or isn't ours"
    if by < silence.due_by_itself(video)[0]:
        return _NOT_DUE
    if silence.is_too_late_by_itself(video):
        return "it waits on To send"
    if why := silence.wants_no_follow_up(of_shop):
        return why
    if drafts.being_read(of_shop):
        return "an email of the shop's is not sorted yet"
    if not silence.is_followed(thread, of_shop):
        return "a mailbox of the shop's isn't read"
    if _another_email_comes(thread, video, shops):
        return "another email to the shop waits"
    if thread.mailbox.kind == Mailbox.Kind.INSTANTLY and _answered(thread) is None:
        return "only a machine answered, and Instantly can write to nobody else there"
    return ""


def _another_email_comes(
    thread: OutreachThread, video: OutreachMessage, shops: chats.Shops
) -> bool:
    """Whether Julian has something else to send or to decide for this shop first: an email on To
    send, a video being made, or the video email had another shop's link in it."""
    making = AutomaticAd.under_way()
    return (
        _email_waits(_of_shop(thread, shops))
        or drafts.is_asked_about(thread, shops)
        or (making.exists() and making.filter(thread__in=_of_shop(thread, shops)).exists())
        # Also one he dismissed: a wrong guess there is his to follow up from To send.
        or WrongLink.objects.filter(message=video).exists()
    )


def _email_waits(of_shop: QuerySet[OutreachThread]) -> bool:
    waiting = Draft.objects.filter(thread__in=of_shop, state=Draft.State.WAITING)
    return waiting.exclude(kind__in=Draft.WORDLESS).exists()


def _answered(thread: OutreachThread) -> OutreachMessage | None:
    """The shop's email the follow-up answers. Never a ticket robot's: with none, Gmail writes to
    the shop's own address."""
    reply = sorting.shown_replies([thread]).get(thread.pk)
    return None if reply is None or reply.pile == OutreachThread.Pile.MACHINE else reply


def _sent_from(inbox: str, since: datetime) -> int:
    """How many emails we know of went out from this inbox, one that may have gone too."""
    sent = OutreachMessage.objects.filter(
        thread__inbox__iexact=inbox, sender=OutreachMessage.Sender.JULIAN, at__gte=since
    )
    unsure = Draft.objects.filter(
        thread__inbox__iexact=inbox, state=Draft.State.WAITING, send_began_at__gte=since
    )
    return sent.count() + unsure.count()


def _today() -> datetime:
    now = timezone.now().astimezone(timeline.PACIFIC)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _wrote_lately(thread: OutreachThread, now: datetime) -> bool:
    apart = timedelta(minutes=_LEAST_APART + thread.pk % _MORE_APART)
    return _sent_from(thread.inbox, now - apart) > 0


def _read_again(thread: OutreachThread, shops: chats.Shops, left: int) -> bool:
    """Take in what the shop's threads hold now, and say if its inbox may send one more today, of
    the `left` that wait there."""
    for one in _of_shop(thread, shops).select_related("mailbox"):
        mailboxes.refresh(one)
    thread.refresh_from_db()
    kind = Mailbox.Kind(thread.mailbox.kind)
    sent, beside = mailboxes.sent_since(thread, _today())
    # Gmail's search learns of an email a little after it went.
    most_sent: float = max(sent, _sent_from(thread.inbox, _today()))
    if kind == Mailbox.Kind.INSTANTLY:
        # What its campaigns may still send today counts as sent.
        limit = _campaigns_limit(thread.inbox.lower(), beside + left)
        most_sent = max(most_sent, beside + max(sent - beside, limit))
    if most_sent < MOST_A_DAY[kind]:
        return True
    logger.info("Inbox of thread %s has no room for a follow-up today", thread.pk)
    return False


def _send(thread: OutreachThread, shops: chats.Shops) -> None:
    draft = _marked(thread, shops)
    if draft is None:
        return
    try:
        mailboxes.reply(thread, draft.text, to=_answered(thread))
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


def _marked(thread: OutreachThread, shops: chats.Shops) -> Draft | None:
    """The follow-up, kept as being sent before it goes, so that nothing that goes wrong can send
    it twice. None when that changed since we looked."""
    with transaction.atomic():
        of_shop = _of_shop(thread, shops)
        # All of them, always in the same order, so that two that lock never wait on each other.
        list(of_shop.select_for_update().order_by("pk"))
        locked = drafts.locked(thread.pk)
        if locked is None or silence.wants_no_follow_up(of_shop) or _email_waits(of_shop):
            return None
        video = silence.unanswered_video(locked, silence.AFTER_WATCHING, of_shop)
        if video is None or not silence.goes_by_itself(video):
            return None
        text = writing.automatic_follow_up(
            watched=silence.due_by_itself(video)[1],
            several=silence.several_videos(of_shop),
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
