"""The outreach's work in the background."""

import logging

from celery import shared_task

from jobs.job_locks import try_one_at_a_time

from . import instantly, mailboxes

logger = logging.getLogger(__name__)

# Which Postgres advisory lock stands for "one check of a mailbox at a time".
_CHECK_LOCK = 2017


@shared_task
def check_mailboxes() -> None:
    """Every 30 seconds (adforge/settings.py:CELERY_BEAT_SCHEDULE): take in new emails. A
    failed check says so in the log and the next one makes up for it."""
    if not instantly.has_key():
        return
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
