"""Keeping an email that just went out."""

import logging
from datetime import datetime

from django.db import DatabaseError, InterfaceError

from .errors import NotSent
from .models import OutreachMessage, OutreachThread, SideThread

logger = logging.getLogger(__name__)


def keep_sent(
    thread: OutreachThread,
    external_id: str,
    text: str,
    at: datetime,
    side: SideThread | None = None,
) -> OutreachMessage:
    """Keep Julian's reply. The next check finds the same email by the same id, so it stays
    one. The email is out by now: with the database failing, whoever sent it must hear that it
    may have gone, never an error that looks like it didn't."""
    try:
        return OutreachMessage.objects.get_or_create(
            thread=thread,
            external_id=external_id,
            defaults={
                "sender": OutreachMessage.Sender.JULIAN,
                "text": text,
                "at": at,
                "side_thread": side,
            },
        )[0]
    except (DatabaseError, InterfaceError) as error:
        logger.error(
            "A sent email of thread %s couldn't be kept (%s)", thread.pk, type(error).__name__
        )
        raise NotSent("The email went, but couldn't be kept.", may_have_gone=True) from None
