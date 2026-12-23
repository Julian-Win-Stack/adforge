"""The one way in to a mailbox, whichever kind it is: read what is new, and send a reply in a
thread. Each kind has a module with `check(mailbox)`, `refresh(thread)` and
`reply(thread, text, to)`."""

from typing import Protocol

from . import instantly
from .models import Mailbox, OutreachMessage, OutreachThread


class _Mail(Protocol):
    def check(self, mailbox: Mailbox) -> None: ...

    def refresh(self, thread: OutreachThread) -> None: ...

    def reply(
        self, thread: OutreachThread, text: str, to: OutreachMessage | None = None
    ) -> OutreachMessage: ...


_MAIL: dict[str, _Mail] = {Mailbox.Kind.INSTANTLY: instantly}


def instantly_mailbox() -> Mailbox:
    """The one row Instantly has, connected or not."""
    return Mailbox.objects.get_or_create(kind=Mailbox.Kind.INSTANTLY, address="")[0]


def check(mailbox: Mailbox) -> None:
    """Take in the outreach emails that are new since the last check."""
    _MAIL[mailbox.kind].check(mailbox)


def refresh(thread: OutreachThread) -> None:
    """Take in what this one thread holds that we don't have yet. Raises errors.MailboxDown."""
    _MAIL[thread.mailbox.kind].refresh(thread)


def reply(thread: OutreachThread, text: str, to: OutreachMessage | None = None) -> OutreachMessage:
    """Send this text as Julian's reply in this thread, from the inbox the thread is in, and
    keep it. It answers the shop's email `to`, or its newest without one. Raises
    errors.NotSent when it didn't go, or may not have."""
    return _MAIL[thread.mailbox.kind].reply(thread, text, to)
