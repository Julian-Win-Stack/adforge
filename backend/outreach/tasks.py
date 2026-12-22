"""The outreach's work in the background."""

import logging

from celery import shared_task

from jobs.job_locks import try_one_at_a_time

from . import automatic_reply, instantly, mailboxes, shop_links, sorting
from .models import OutreachMessage, OutreachThread, ShopLink

logger = logging.getLogger(__name__)

# Which Postgres advisory lock stands for "one check of a mailbox at a time".
_CHECK_LOCK = 2017
# The same for "one sorting of a message at a time".
_SORT_LOCK = 20191
# Work not begun by the next check is dropped: that check queues it again.
_UNTIL_NEXT_CHECK = 30


@shared_task
def check_mailboxes() -> None:
    """Every 30 seconds (adforge/settings.py:CELERY_BEAT_SCHEDULE): take in new emails. A
    failed check says so in the log and the next one makes up for it. Then sort and answer
    whatever still waits for it."""
    try:
        if instantly.has_key():
            _check_instantly()
    finally:
        sort_and_answer_waiting()


def _check_instantly() -> None:
    mailbox = mailboxes.instantly_mailbox()
    with try_one_at_a_time(_CHECK_LOCK, str(mailbox.pk)) as ours:
        if not ours:
            return
        # Read again inside the lock: the check before this one may have just moved on.
        mailbox.refresh_from_db()
        try:
            mailboxes.check(mailbox)
        except instantly.InstantlyError as error:
            logger.warning("Checking Instantly for new emails stopped: %s", error)


@shared_task
def take_in_instantly_email(email_id: str) -> None:
    """Instantly told us about a reply (outreach/connections.py:InstantlyReplies). If it can't
    be read now, the next check finds it."""
    try:
        instantly.take_in_email(mailboxes.instantly_mailbox(), email_id)
    except instantly.InstantlyError as error:
        logger.warning("Taking in an email Instantly told us about stopped: %s", error)
        return
    sort_and_answer_waiting()


def sort_and_answer_waiting() -> None:
    """Queue every shop's email that is not sorted yet, and every clear yes still due for its
    automatic reply."""
    unsorted = sorting.waiting()
    for waiting in (unsorted, automatic_reply.due()):
        # The newest first: a shop that wrote just now never waits behind old ones.
        for pk in waiting.order_by("-at").values_list("pk", flat=True):
            sort_and_answer.apply_async((pk,), expires=_UNTIL_NEXT_CHECK)


@shared_task
def sort_and_answer(message_id: int) -> None:
    """Sort one email from a shop, and when it is a clear yes send the automatic reply, if its
    rules allow it (automatic_reply.py)."""
    with try_one_at_a_time(_SORT_LOCK, str(message_id)) as ours:
        if not ours:
            return
        message = (
            OutreachMessage.objects.select_related("thread")
            .filter(pk=message_id, pile=OutreachThread.Pile.NOT_SORTED)
            .first()
        )
        if message is not None:
            sorting.sort(message)
        link = automatic_reply.answer(message_id)
    if link is not None:
        find_shop_link_product.delay(link.pk)


@shared_task
def find_shop_link_product(link_id: int) -> None:
    """Find the product's page for a shop's link. The link has already gone out; its page says
    "Finding your product…" until this is done."""
    link = ShopLink.objects.select_related("thread").filter(pk=link_id).first()
    if link is not None:
        shop_links.find_product(link)


@shared_task
def retry_emails() -> None:
    """Every 10 minutes (adforge/settings.py:CELERY_BEAT_SCHEDULE): the emails no check could
    take in."""
    if not instantly.has_key():
        return
    try:
        instantly.try_again(mailboxes.instantly_mailbox())
    except instantly.InstantlyError as error:
        logger.warning("Trying Instantly's emails again stopped: %s", error)


@shared_task
def keep_instantly_telling_us() -> None:
    """Every 10 minutes (adforge/settings.py:CELERY_BEAT_SCHEDULE): see that Instantly still
    tells this machine about new replies."""
    if not instantly.has_key():
        return
    try:
        instantly.keep_webhook()
    except instantly.InstantlyError as error:
        logger.warning("Asking Instantly to tell us about replies stopped: %s", error)
