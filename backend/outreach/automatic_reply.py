"""The automatic reply to a clear yes (ticket #2019, ADR 0056), once per shop. It and the
follow-up to a silent shop (automatic_follow_up.py) are the only emails AdForge sends to a shop by
itself. The model only says yes (sorting.py); whether the reply may go is decided here, in code."""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from adforge import monitoring
from jobs.job_locks import try_one_at_a_time

from . import mailboxes, shop_links, sorting, writing
from .errors import MailboxDown, NotSent
from .models import (
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
    WritingRules,
)

logger = logging.getLogger(__name__)

Pile = OutreachThread.Pile
Sender = OutreachMessage.Sender

# Which Postgres advisory lock stands for "one automatic reply per shop at a time".
_LOCK = 2019
# How long a reply that can't go out (the mailbox is down) is tried again, at each check.
TRIED_FOR = timedelta(hours=1)


def due() -> QuerySet[OutreachMessage]:
    """The clear yeses the sorter found that are neither answered nor turned down yet."""
    return OutreachMessage.objects.filter(answer_due_since__isnull=False)


def answer(message_id: int) -> ShopLink | None:
    """Send the automatic reply to this clear yes if every rule allows it. Returns the shop's
    link when it went, for the product search to start. When it can't go right now the message
    stays due, and the next check calls this again."""
    message = due().select_related("thread__mailbox").filter(pk=message_id).first()
    if message is None:
        return None
    with try_one_at_a_time(_LOCK, message.thread.shop_email.lower()) as ours:
        if not ours:
            return None
        message = due().select_related("thread__mailbox").filter(pk=message_id).first()
        return _answer(message) if message else None


def _answer(message: OutreachMessage) -> ShopLink | None:
    thread, since = message.thread, message.answer_due_since
    if since and thread.auto_replied_at and thread.auto_replied_at >= since:
        # Marked as sent by a worker that stopped before it knew: never sent a second time.
        _may_not_have_gone(message)
        return ShopLink.objects.filter(thread=thread).first()
    if not _allowed(message):
        return None
    if mailboxes.connected_gmail().filter(all_searched_at=None).exists():
        # The shop may have said no in a thread not taken in yet.
        _try_later(message, "a Gmail account is still read for the first time")
        return None
    try:
        # Julian may have written a moment ago, or the shop again: read the thread as it is now.
        mailboxes.refresh(thread)
    except Exception as error:
        # Also one nobody foresaw: what couldn't be read may be a no, and the reply must not be
        # left due for good. Only the mailbox's own words are sure to hold none of the shop's.
        _try_later(message, str(error) if isinstance(error, MailboxDown) else type(error).__name__)
        return None
    message.refresh_from_db()
    thread.refresh_from_db()
    if not _allowed(message):
        return None
    if OutreachMessage.objects.filter(thread__in=_same_shop(thread), pile=Pile.NOT_SORTED).exists():
        return None  # Older or newer, it may be a no; its sorting is on the way.
    return _send(message)


def _send(message: OutreachMessage) -> ShopLink | None:
    thread = message.thread
    # Marked before it is sent, so that nothing that goes wrong can send it twice.
    with transaction.atomic():
        if not OutreachThread.objects.filter(
            pk=thread.pk, auto_replied_at=None, never_write=False
        ).update(auto_replied_at=timezone.now()):
            return None
        # This one answers the shop's other yeses too. So a message still due in a thread
        # marked after it became due is the one a stopped worker was answering (_answer).
        due().filter(thread__in=_same_shop(thread)).exclude(pk=message.pk).update(
            answer_due_since=None
        )
    had_link = ShopLink.objects.filter(thread=thread).exists()
    link = shop_links.for_thread(thread, sent=False)
    text = writing.filled(
        _words(),
        their_link=shop_links.address(settings.PUBLIC_APP_URL, link),
        product=thread.product_name,
    )
    try:
        mailboxes.reply(thread, text, to=message)
    except NotSent as error:
        if not error.may_have_gone:
            OutreachThread.objects.filter(pk=thread.pk).update(auto_replied_at=None)
            if not had_link:
                link.delete()  # Nobody got it, and Activity would say "Link sent".
            _try_later(message, str(error))
            return None
        shop_links.went_out(thread, text)
        _may_not_have_gone(message)
        return link
    shop_links.went_out(thread, text)
    _done(message)
    return link


def _allowed(message: OutreachMessage) -> bool:
    """Whether every rule lets the reply go. When one doesn't, the message is no longer due."""
    left_as_it_is = _nothing_to_do(message)
    waits = "" if left_as_it_is else _waits_for_julian(message)
    if left_as_it_is or waits:
        why = left_as_it_is or waits
        logger.info("No automatic reply to outreach message %s: %s", message.pk, why)
        _done(message)
    if waits:
        sorting.leave_to_julian(message)
    return not (left_as_it_is or waits)


def _nothing_to_do(message: OutreachMessage) -> str:
    """The rule that stops the reply and leaves the message in its pile, or ""."""
    on_since = OutreachSettings.current().automatic_reply_on_since
    if on_since is None:
        return "it is switched off"
    if message.at <= on_since:
        return "the reply came before it was switched on"
    if message.pile != Pile.YES:
        return "it is not a clear yes"
    if _same_shop(message.thread).filter(never_write=True).exists():
        return "the shop said no before"
    return ""


def _waits_for_julian(message: OutreachMessage) -> str:
    """The rule that stops the reply and makes the message "anything else", so that Julian
    answers it himself, or ""."""
    thread = message.thread
    if message.interest == -1:
        return "Instantly says not interested"
    if OutreachMessage.objects.filter(sorting.cut_short(), pk=message.pk).exists():
        return "only a part of its words is here"
    if _same_shop(thread).filter(auto_replied_at__isnull=False).exists():
        return "the shop already got it"
    julians = [email.at for email in thread.messages.filter(sender=Sender.JULIAN)]
    if len(julians) != 1 or julians[0] >= message.at:
        return "Julian wrote again after his first email, or that email is not known"
    if _newer(message).filter(pile__in=[Pile.NO, Pile.OTHER]).exists():
        return "the shop wrote something else since"
    if not thread.product_name.strip() and writing.names_product(_words()):
        return "the product's name is not known"
    if ShopLink.objects.filter(thread=thread, switched_off_at__isnull=False).exists():
        return "the shop's link is switched off"
    if not settings.PUBLIC_APP_URL:
        return "this machine has no public address to link to"
    return ""


def _same_shop(thread: OutreachThread) -> QuerySet[OutreachThread]:
    """This thread and any other with the same shop: it can have been written to twice."""
    return OutreachThread.objects.filter(shop_email__iexact=thread.shop_email)


def _newer(message: OutreachMessage) -> QuerySet[OutreachMessage]:
    """What the shop wrote after this message."""
    return message.thread.messages.filter(sender=Sender.SHOP, at__gte=message.at).exclude(
        pk=message.pk
    )


def _words() -> str:
    return writing.writing_rules(WritingRules.Kind.AUTOMATIC_REPLY).text


def _done(message: OutreachMessage) -> None:
    message.answer_due_since = None
    message.save(update_fields=["answer_due_since"])


def _try_later(message: OutreachMessage, why: str) -> None:
    since = message.answer_due_since
    if since and timezone.now() < since + TRIED_FOR:
        logger.warning("The automatic reply to message %s waits: %s", message.pk, why)
        return
    monitoring.failed("automatic_reply_not_sent", why, outreach_message=message.pk)
    _done(message)
    sorting.leave_to_julian(message)


def _may_not_have_gone(message: OutreachMessage) -> None:
    monitoring.failed(
        "automatic_reply_may_not_have_gone",
        "Look in the thread before writing to the shop.",
        outreach_message=message.pk,
    )
    _done(message)
