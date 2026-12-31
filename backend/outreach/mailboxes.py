"""The one way in to a mailbox, whichever kind it is: read what is new, and send a reply in a
thread. Each kind has a module with `check(mailbox)`, `refresh(thread)`,
`reply(thread, text, to)` and `sent_since(thread, since)`."""

from datetime import datetime
from typing import Protocol

from django.db.models import QuerySet

from . import gmail, instantly
from .models import Mailbox, OutreachMessage, OutreachThread


class _Mail(Protocol):
    def check(self, mailbox: Mailbox) -> None: ...

    def refresh(self, thread: OutreachThread) -> None: ...

    def reply(
        self, thread: OutreachThread, text: str, to: OutreachMessage | None = None
    ) -> OutreachMessage: ...

    def sent_since(self, thread: OutreachThread, since: datetime) -> tuple[int, int]: ...


_MAIL: dict[str, _Mail] = {Mailbox.Kind.INSTANTLY: instantly, Mailbox.Kind.GMAIL: gmail}


def instantly_mailbox() -> Mailbox:
    """The one row Instantly has, connected or not."""
    return Mailbox.objects.get_or_create(kind=Mailbox.Kind.INSTANTLY, address="")[0]


def connect_gmail(address: str, password: str) -> Mailbox:
    """Connect a Gmail account, or connect it again, once Gmail let us in with this app
    password. Raises gmail.GmailError with the plain reason when it didn't. Its emails are
    read by gmail_follower.py, which sees the account within seconds."""
    gmail.Inbox(address, password).close()
    known = Mailbox.objects.filter(kind=Mailbox.Kind.GMAIL)
    mailbox = next((one for one in known if _inbox(one.address) == _inbox(address)), None)
    if mailbox is None:
        mailbox = Mailbox.objects.get_or_create(kind=Mailbox.Kind.GMAIL, address=address)[0]
    mailbox.set_app_password(password)
    mailbox.problem = ""
    mailbox.save(update_fields=["app_password_encrypted", "problem"])
    return mailbox


def _inbox(address: str) -> str:
    """The address its inbox is known by: Gmail lets its own be written with dots anywhere."""
    name, _, domain = address.lower().rpartition("@")
    if domain in ("gmail.com", "googlemail.com"):
        return f"{name.replace('.', '')}@gmail.com"
    return f"{name}@{domain}"


def connected_gmail() -> QuerySet[Mailbox]:
    """The connected Gmail accounts. A removed one's row stays, without its password: its
    threads say which shops must never be written to again."""
    return Mailbox.objects.filter(kind=Mailbox.Kind.GMAIL).exclude(app_password_encrypted="")


def remove_gmail(mailbox: Mailbox) -> None:
    """Forget a Gmail account's app password, so that nothing is read or sent there."""
    mailbox.set_app_password("")
    mailbox.problem = ""
    mailbox.save(update_fields=["app_password_encrypted", "problem"])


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


def sent_since(thread: OutreachThread, since: datetime) -> tuple[int, int]:
    """How many emails, of any kind, went out since then from the inbox this thread is in, and
    how many of them no Instantly campaign sent.
    Raises errors.MailboxDown."""
    return _MAIL[thread.mailbox.kind].sent_since(thread, since)
