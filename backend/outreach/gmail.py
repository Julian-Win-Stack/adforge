"""Gmail, one account at a time, with an app password: finding the outreach threads, reading
them over IMAP, and answering in them over SMTP.

Only outreach threads are opened: those whose first email this account sent and says "video ad"
or "video ads". Gmail's own search finds them; of every other email nothing but its thread's
number is asked for, never its sender, subject or words. Nothing is marked read or changed.

The app password goes from Mailbox.app_password() straight into the sign-in. Gmail's errors
are said again in our own words, so that no error or log line holds it."""

import imaplib
import logging
import re
import smtplib
import ssl
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from email import message_from_bytes
from email.charset import QP, Charset
from email.errors import HeaderParseError
from email.header import Header, decode_header, make_header
from email.message import Message
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, getaddresses, make_msgid
from itertools import batched
from typing import Any
from urllib.parse import quote, urlsplit

from django.conf import settings
from django.db import InterfaceError, OperationalError, transaction
from django.utils import timezone

from .errors import MailboxDown, NotSent
from .instantly import email_text
from .models import EmailToRetry, Mailbox, OutreachMessage, OutreachThread
from .sent import keep_sent
from .shop_names import shop_domain, shop_name

logger = logging.getLogger(__name__)

# What tells an outreach thread: its first email says this (spec #2012).
_SAYS_IT = re.compile(r"\bvideo ads?\b")
# The same for Gmail's search, which finds whole words only: "video ad" alone doesn't find the
# emails that say "3 video ads" (seen live, Dec 22 2026).
_SEARCH = r"in:sent {\"video ad\" \"video ads\"}"
# Gmail's search learns of a sent email a little after it went, so each check looks for new
# outreach threads this far back again.
_LOOK_BACK = timedelta(days=2)
_TIMEOUT = 30.0
# An email's words come before its attachments, so its start is enough.
_EMAIL_BYTES = 1_000_000
_UIDS_A_CALL = 200
# How long until the emails put aside are tried again.
_RETRY_SECONDS = 600.0
# A References header is one line, and an email's line ends at 998 characters.
_REFERENCES_LENGTH = 900


class GmailError(MailboxDown):
    """Gmail didn't do what was asked. Its words are ours, for staff to read."""


class GmailRefused(GmailError):
    """Gmail doesn't let us into this account: trying again soon won't help."""


NOT_ANSWERING = "Gmail isn't answering right now."


# --- Signing in ---


def _plain_reason(said: str) -> str:
    """Why Gmail refused a sign-in, in plain words; its own words when they are new to us."""
    low = said.lower()
    if "application-specific password" in low:
        return (
            "Gmail wants an app password here, not the account's normal password. "
            "Make one at myaccount.google.com/apppasswords."
        )
    if "invalid credentials" in low or "username and password not accepted" in low:
        return "Gmail says the address or the app password is wrong."
    if "imap" in low and ("disabled" in low or "not enabled" in low):
        return "Gmail says IMAP is turned off for this account. Turn it on in Gmail's settings."
    words = re.sub(r"\[[^\]]*\]|\(failure\)", "", said, flags=re.IGNORECASE).strip()
    return f"Gmail refused this account: {words[:200]}" if words else "Gmail refused this account."


@contextmanager
def _said_in_our_words() -> Iterator[None]:
    try:
        yield
    except (imaplib.IMAP4.error, OSError) as error:
        logger.info("Gmail stopped answering (%s)", type(error).__name__)
        raise GmailError(NOT_ANSWERING) from None


class _NotOpened(Exception):
    """Gmail wouldn't hand over this one email; others may be fine."""


@dataclass(frozen=True)
class Email:
    """One email, with what we use of it."""

    id: str
    # The id it left us with, when Gmail gave it a new one.
    first_id: str
    at: datetime
    from_name: str
    from_address: str
    to: list[str]
    reply_to: str
    subject: str
    text: str
    was_sent: bool


class Inbox:
    """A signed-in account with all its mail open, read-only."""

    def __init__(self, address: str, password: str) -> None:
        # Threads found not to be outreach ones, so that they are looked at once.
        self.passed_over: set[str] = set()
        self.numbering = 0
        self.tried_again_at: float | None = None
        self._gmail = _open_imap()
        try:
            self._sign_in(address, password)
            with _said_in_our_words():
                self._all_mail = self._find_all_mail()
                self.look()
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Inbox:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._gmail.shutdown()

    def _sign_in(self, address: str, password: str) -> None:
        try:
            self._gmail.login(address, password)
        except imaplib.IMAP4.abort, OSError:
            raise GmailError(NOT_ANSWERING) from None
        except imaplib.IMAP4.error as error:
            said = error.args[0] if error.args else ""
            words = said.decode(errors="replace") if isinstance(said, bytes) else str(said)
            raise GmailRefused(_plain_reason(words)) from None
        except Exception as error:
            # Never let out as it is: its trace holds the password, and goes to Sentry.
            logger.error("Signing in to Gmail failed (%s)", type(error).__name__)
            raise GmailError(NOT_ANSWERING) from None

    def _find_all_mail(self) -> str:
        """The name of "All Mail", which each account has in its own language."""
        for line in _ok(self._gmail.list()):
            if isinstance(line, bytes) and rb"\All" in line.partition(b")")[0]:
                return line.partition(b")")[2].strip().partition(b" ")[2].decode()
        raise GmailRefused(
            "Gmail hides All Mail from AdForge. In Gmail's settings, under Labels, "
            'tick "Show in IMAP" for All Mail.'
        )

    def look(self) -> tuple[int, int]:
        """Look at the mail as it is now. The number of this numbering of the emails (Gmail can
        start a new one) and the number the next email will get."""
        with _said_in_our_words():
            _ok(self._gmail.select(self._all_mail, readonly=True))
            numbers = [self._gmail.response(name)[1][0] for name in ("UIDVALIDITY", "UIDNEXT")]
            if None in numbers:
                raise imaplib.IMAP4.error("no numbers")
            self.numbering = int(numbers[0])
            return self.numbering, int(numbers[1])

    def search(self, *asked: str) -> list[int]:
        """The numbers of the emails found, the oldest first."""
        with _said_in_our_words():
            found = _ok(self._gmail.uid("SEARCH", *asked))
            return sorted(int(uid) for part in found if part for uid in part.split())

    def thread_ids(self, uids: str) -> dict[int, str]:
        """The thread each of these emails is in, and nothing else about them."""
        with _said_in_our_words():
            lines = _ok(self._gmail.uid("FETCH", uids, "(X-GM-THRID)"))
        found = {}
        for line in lines:
            if isinstance(line, bytes):
                uid, thread = _number(rb"UID", line), _number(rb"X-GM-THRID", line)
                if uid and thread:
                    found[int(uid)] = thread
        return found

    def email(self, uid: int) -> Email | None:
        """Open one email, without marking it read. None when it is gone."""
        about, whole = self._part(
            uid, f"(INTERNALDATE X-GM-MSGID X-GM-LABELS BODY.PEEK[]<0.{_EMAIL_BYTES}>)"
        )
        return _read(about, whole) if whole else None

    def is_answer(self, uid: int) -> bool:
        """Whether an email answers another one. The email itself isn't opened."""
        _, line = self._part(uid, "(BODY.PEEK[HEADER.FIELDS (IN-REPLY-TO)])")
        return b":" in line

    def _part(self, uid: int, asked: str) -> tuple[bytes, bytes]:
        """What Gmail says about an email, and the part of it that was asked for."""
        with _said_in_our_words():
            try:
                kind, parts = self._gmail.uid("FETCH", str(uid), asked)
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                kind, parts = "BAD", []
        if kind != "OK":
            raise _NotOpened(kind)
        about, whole = b"", b""
        for part in parts:
            if isinstance(part, tuple):
                about += part[0]
                if re.search(rb"BODY\[.*\]\S* \{\d+\}$", part[0]):
                    whole = part[1]
                else:
                    # A label with odd letters in it comes this way.
                    about += part[1]
            elif part:
                about += part
        return about, whole

    def wait_for_mail(self, seconds: float) -> None:
        """Return when an email arrives or leaves, or after this long."""
        with _said_in_our_words(), self._gmail.idle(duration=seconds) as said:
            for kind, _ in said:
                if kind in ("EXISTS", "EXPUNGE"):
                    return


def _open_imap() -> imaplib.IMAP4:
    where = urlsplit(settings.GMAIL_IMAP_URL)
    host, port = where.hostname or "", where.port or 993
    with _said_in_our_words():
        if where.scheme != "imaps":
            return imaplib.IMAP4(host, port, timeout=_TIMEOUT)
        # Without a context of ours, Python doesn't check that this is Gmail at all.
        return imaplib.IMAP4_SSL(
            host, port, ssl_context=ssl.create_default_context(), timeout=_TIMEOUT
        )


def _ok(answer: tuple[str, list[Any]]) -> list[Any]:
    kind, data = answer
    if kind != "OK":
        raise imaplib.IMAP4.error(f"Gmail answered {kind}")
    return data


def _number(name: bytes, line: bytes) -> str:
    found = re.search(rb"\b" + name + rb" (\d+)", line)
    return found[1].decode() if found else ""


# --- Reading one email ---


def _read(about: bytes, whole: bytes) -> Email:
    mail = message_from_bytes(whole)
    arrived = re.search(rb'INTERNALDATE "([^"]+)"', about)
    senders = _addresses(mail, "From") or [("", "")]
    return Email(
        id=_message_id(mail, "Message-ID") or f"gmail-{_number(rb'X-GM-MSGID', about)}",
        first_id=_message_id(mail, "X-Google-Original-Message-ID"),
        at=(
            datetime.strptime(arrived[1].decode().strip(), "%d-%b-%Y %H:%M:%S %z")
            if arrived
            else timezone.now()
        ),
        from_name=senders[0][0],
        from_address=senders[0][1],
        to=[address for _, address in _addresses(mail, "To")],
        reply_to=next((address for _, address in _addresses(mail, "Reply-To")), ""),
        subject=_header(mail, "Subject"),
        text=_words(mail),
        was_sent=rb"\Sent" in about,
    )


def _header(mail: Message, name: str) -> str:
    return _decoded(next(iter(_raw(mail, name)), ""))


def _raw(mail: Message, name: str) -> list[str]:
    """A header each time it is there, as it came. Some mail programs write letters like é
    straight into it, without the encoding a header should have."""
    return [
        str(value).encode("ascii", "surrogateescape").decode("utf-8", "replace")
        for key, value in mail.raw_items()
        if key.lower() == name.lower()
    ]


def _decoded(words: str) -> str:
    """A header's words as they read, on one line."""
    try:
        if "=?" in words:
            words = str(make_header(decode_header(words)))
    except LookupError, ValueError, HeaderParseError:
        pass  # An encoding nobody knows, or a broken one: its letters as they came.
    return " ".join(words.replace("\x00", "").split())


def _addresses(mail: Message, name: str) -> list[tuple[str, str]]:
    """Each name and address in a header. The addresses are taken out before the names are
    decoded: a decoded name can hold a comma or an @ of its own."""
    return [
        (_decoded(shown), address.lower())
        for shown, address in getaddresses(_raw(mail, name))
        if "@" in address
    ]


def _message_id(mail: Message, name: str) -> str:
    return "".join(str(mail[name] or "").replace("\x00", "").split())[:998]


def _words(mail: Message) -> str:
    body: dict[str, str] = {}
    for part in mail.walk():
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html") or part.get_filename():
            continue
        raw = part.get_payload(decode=True)
        if not isinstance(raw, bytes):
            continue
        try:
            text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        body.setdefault(kind.partition("/")[2].replace("plain", "text"), text)
    return email_text(body)


# --- Following the outreach threads ---


def check(mailbox: Mailbox) -> None:
    """Take in the outreach emails that are new since the last check."""
    with Inbox(mailbox.address, mailbox.app_password()) as inbox:
        take_in_new(mailbox, inbox)


def refresh(thread: OutreachThread) -> None:
    """Take in whatever this thread holds in Gmail that we don't have yet. GmailError when we
    still don't have all of it after that."""
    mailbox = thread.mailbox
    with Inbox(mailbox.address, mailbox.app_password()) as inbox:
        uids = inbox.search("X-GM-THRID", thread.external_id)
        for uid in uids:
            _take_in(mailbox, inbox, uid, thread.external_id)
        if mailbox.to_retry.filter(external_id__in=[_email_key(inbox, n) for n in uids]).exists():
            raise GmailError("An email of the thread couldn't be read.")


def take_in_new(mailbox: Mailbox, inbox: Inbox) -> None:
    """Take in what is new in the followed threads, then start following new ones. Cut short,
    the next check goes on from there."""
    started = timezone.now()
    numbering, upcoming = inbox.look()
    if mailbox.next_uid is None:
        # Never read: each thread is read whole as it is found.
        start = upcoming
    elif mailbox.uid_validity != numbering:
        start = 1
    else:
        start = mailbox.next_uid
    if inbox.tried_again_at is None or time.monotonic() - inbox.tried_again_at > _RETRY_SECONDS:
        inbox.tried_again_at = time.monotonic()
        _try_again(mailbox, inbox)
    followed = set(mailbox.threads.values_list("external_id", flat=True))
    if start < upcoming:
        for uid, thread_id in inbox.thread_ids(f"{start}:{upcoming - 1}").items():
            if thread_id in followed:
                _take_in(mailbox, inbox, uid, thread_id)
    if (mailbox.uid_validity, mailbox.next_uid) != (numbering, upcoming):
        mailbox.uid_validity, mailbox.next_uid = numbering, upcoming
        mailbox.save(update_fields=["uid_validity", "next_uid"])

    aside = set(mailbox.to_retry.values_list("external_id", flat=True))
    for thread_id, uids in _saying_the_phrase(mailbox, inbox).items():
        if thread_id in followed or thread_id in inbox.passed_over:
            continue
        if f"thread {thread_id}" in aside:
            continue
        # The first read of an account takes minutes: it stops when the account is removed.
        if not Mailbox.objects.filter(
            pk=mailbox.pk, app_password_encrypted=mailbox.app_password_encrypted
        ).exists():
            return
        _follow(mailbox, inbox, thread_id, uids)
    mailbox.all_searched_at = mailbox.all_searched_at or started
    mailbox.last_checked_at = started
    mailbox.problem = ""
    mailbox.save(update_fields=["all_searched_at", "last_checked_at", "problem"])


def _done(mailbox: Mailbox, what: str, work: Callable[[], None]) -> None:
    """Take in one email or thread. One that can't be read or kept is put aside, to be tried
    again: met by every check, it would keep all later ones out. Gmail or the database not
    answering still stops the check."""
    aside = EmailToRetry.objects.filter(mailbox=mailbox, external_id=what)
    try:
        with transaction.atomic():
            work()
    except GmailError, InterfaceError, OperationalError:
        raise
    except Exception as error:
        # Not the error's own words: they can hold the shop's.
        logger.error("Gmail's %s couldn't be kept (%s)", what, type(error).__name__)
        EmailToRetry.objects.get_or_create(mailbox=mailbox, external_id=what)
    else:
        aside.delete()


def _email_key(inbox: Inbox, uid: int) -> str:
    return f"email {inbox.numbering}:{uid}"


def _take_in(mailbox: Mailbox, inbox: Inbox, uid: int, thread_id: str) -> None:
    """Take in one email of a followed thread."""

    def work() -> None:
        if email := inbox.email(uid):
            _keep(mailbox, mailbox.threads.get(external_id=thread_id), email)

    _done(mailbox, _email_key(inbox, uid), work)


def _try_again(mailbox: Mailbox, inbox: Inbox) -> None:
    """Take in the emails and threads put aside."""
    for aside in EmailToRetry.objects.filter(mailbox=mailbox):
        kind, _, number = aside.external_id.partition(" ")
        if kind == "thread":
            _follow(mailbox, inbox, number, set(inbox.search("X-GM-RAW", _raw_search())))
            continue
        numbering, _, uid = number.partition(":")
        thread_id = inbox.thread_ids(uid).get(int(uid))
        if int(numbering) != inbox.numbering or thread_id is None:
            # Gmail numbered its mail anew, and all of it is read again; or the email is gone.
            aside.delete()
        else:
            _take_in(mailbox, inbox, int(uid), thread_id)


def _raw_search(since: datetime | None = None) -> str:
    asked = _SEARCH
    if since:
        asked += f" after:{int(since.timestamp())}"
    return f'"{asked}"'


def _saying_the_phrase(mailbox: Mailbox, inbox: Inbox) -> dict[str, set[int]]:
    """The emails this account sent that say "video ad", by thread: in all of its mail until
    that was searched once, then in the last days."""
    checked = mailbox.last_checked_at if mailbox.all_searched_at else None
    asked = _raw_search(checked - _LOOK_BACK if checked else None)
    threads: dict[str, set[int]] = {}
    for some in batched(inbox.search("X-GM-RAW", asked), _UIDS_A_CALL, strict=False):
        for uid, thread_id in inbox.thread_ids(",".join(map(str, some))).items():
            threads.setdefault(thread_id, set()).add(uid)
    return threads


def _follow(mailbox: Mailbox, inbox: Inbox, thread_id: str, saying_it: set[int]) -> None:
    """Follow this thread, if its first email is one of those this account sent saying
    "video ad". Only then is any of it opened."""

    def work() -> None:
        uids = inbox.search("X-GM-THRID", thread_id)
        # An answer that comes first answers an email that was deleted: someone else began it.
        if uids and uids[0] in saying_it and not inbox.is_answer(uids[0]):
            first = inbox.email(uids[0])
            if first and _begin(mailbox, inbox, thread_id, first, uids[1:]):
                later.extend(uids[1:])
                return
        inbox.passed_over.add(thread_id)

    later: list[int] = []
    _done(mailbox, f"thread {thread_id}", work)
    for uid in later:
        _take_in(mailbox, inbox, uid, thread_id)


def _begin(mailbox: Mailbox, inbox: Inbox, thread_id: str, first: Email, later: list[int]) -> bool:
    """Keep a new thread with its first email. False when it is no outreach thread. Its later
    emails are put aside in the same go, so that a check cut short doesn't lose them."""
    # Gmail's search can be looser than its words: look for the phrase ourselves.
    says_it = _SAYS_IT.search(" ".join(f"{first.subject} {first.text}".lower().split()))
    ours = {mailbox.address.lower(), first.from_address}
    shop_email = next((address for address in first.to if address not in ours), "")
    if not (first.was_sent and says_it and shop_email):
        return False
    website = shop_domain(shop_email)
    thread, _ = OutreachThread.objects.get_or_create(
        mailbox=mailbox,
        external_id=thread_id,
        defaults={
            "inbox": first.from_address,
            "shop_email": shop_email[:254],
            "shop_name": shop_name("", shop_email, website)[:200],
            "website": website[:255],
            "product_name": product_name(first.text)[:300],
            "open_url": open_url(mailbox.address, thread_id),
            "subject": first.subject[:998],
        },
    )
    _keep(mailbox, thread, first)
    for uid in later:
        EmailToRetry.objects.get_or_create(mailbox=mailbox, external_id=_email_key(inbox, uid))
    # An old thread can come in after a newer one: the newest name is the one he uses now.
    newer = OutreachMessage.objects.filter(
        thread__mailbox=mailbox, sender=OutreachMessage.Sender.JULIAN, at__gt=first.at
    )
    if first.from_name and first.from_name != mailbox.sender_name and not newer.exists():
        mailbox.sender_name = first.from_name[:200]
        mailbox.save(update_fields=["sender_name"])
    return True


def open_url(address: str, thread_id: str) -> str:
    """The thread's page in Gmail, in the right account. Julian names a shop's chat with the
    same address, and that is how the two are matched: keep its shape."""
    account = quote(address, safe="@")
    return f"https://mail.google.com/mail/?authuser={account}#all/{int(thread_id):016x}"


def product_name(text: str) -> str:
    """The X of "a video ad of your X" or "3 video ads of your X", from the first email."""
    found = re.search(
        r"video\s+ads?\s+(?:of|for)\s+your\s+(.+?)(?=(?<!\bDr)(?<!\bSt)(?<!\bMr)(?<!\bMrs)(?<!\bNo)[.!?](?:\s|$)|\n\s*\n|$)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    return " ".join(found[1].split()).strip("\"'“”‘’*,;: ") if found else ""


def _keep(mailbox: Mailbox, thread: OutreachThread, email: Email) -> None:
    """Keep an email of a followed thread, once."""
    ours = (mailbox.address.lower(), thread.inbox.lower())
    # An account can send from other addresses too: Gmail's own mark tells those.
    if email.was_sent or email.from_address in ours:
        # A draft, or an email set to go out later, is in the thread before it is sent.
        # One AdForge sent is kept already, under the id it left with.
        if not email.was_sent or thread.messages.filter(external_id=email.first_id).exists():
            return
        OutreachMessage.objects.get_or_create(
            thread=thread,
            external_id=email.id,
            defaults={
                "sender": OutreachMessage.Sender.JULIAN,
                "text": email.text,
                "at": email.at,
            },
        )
        return
    # "Not delivered" comes from Gmail itself: nobody to answer, and no shop's name.
    from_a_person = not re.match(r"(mailer-daemon|postmaster)@", email.from_address)
    from_shop = thread.messages.filter(sender=OutreachMessage.Sender.SHOP)
    if from_a_person and not from_shop.exclude(answer_to="").exists():
        thread.shop_name = shop_name(email.from_name, thread.shop_email, thread.website)[:200]
        thread.save(update_fields=["shop_name"])
    OutreachMessage.objects.get_or_create(
        thread=thread,
        external_id=email.id,
        defaults={
            "sender": OutreachMessage.Sender.SHOP,
            "text": email.text,
            "at": email.at,
            "pile": OutreachThread.Pile.NOT_SORTED,
            "answer_to": (email.reply_to or email.from_address)[:254] if from_a_person else "",
        },
    )


# --- Answering ---


def reply(thread: OutreachThread, text: str, to: OutreachMessage | None = None) -> OutreachMessage:
    """Send this text as Julian's reply to the email `to`, the shop's newest without one, from
    the thread's account. Gmail puts it in Sent by itself. Never tried twice by itself: a
    second try could be a second email."""
    mail = _written(thread, text, to)
    server = _open_smtp(thread.mailbox)
    try:
        server.send_message(mail)
    except (
        smtplib.SMTPRecipientsRefused,
        smtplib.SMTPSenderRefused,
        smtplib.SMTPDataError,
        smtplib.SMTPHeloError,
    ) as error:
        logger.warning("Gmail refused an email (%s)", type(error).__name__)
        raise NotSent("Gmail refused to send this email.", may_have_gone=False) from None
    except OSError:
        raise NotSent("Gmail didn't say if the email went.", may_have_gone=True) from None
    finally:
        server.close()
    return keep_sent(thread, mail["Message-ID"], text, timezone.now())


def sent_since(thread: OutreachThread, since: datetime) -> tuple[int, int]:
    """How many emails this account sent since then, twice: no campaign sends from Gmail. None of
    them is opened."""
    mailbox = thread.mailbox
    with Inbox(mailbox.address, mailbox.app_password()) as inbox:
        sent = len(inbox.search("X-GM-RAW", f'"in:sent after:{int(since.timestamp())}"'))
    return sent, sent


def _written(thread: OutreachThread, text: str, to: OutreachMessage | None) -> MIMEText:
    emails = list(thread.messages.all())
    if not emails:
        raise NotSent("This thread has no email to answer.", may_have_gone=False)
    from_people = [
        one for one in emails if one.answer_to and one.pile != OutreachThread.Pile.MACHINE
    ]
    answered = to or (from_people[-1] if from_people else emails[-1])
    letters = Charset("utf-8")
    letters.body_encoding = QP
    mail = MIMEText(text, "plain", letters)  # type: ignore[arg-type]  # typeshed says str only
    mail["From"] = formataddr((thread.mailbox.sender_name, thread.inbox))
    mail["To"] = answered.answer_to or thread.shop_email
    subject = thread.subject
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    mail["Subject"] = subject if subject.isascii() else Header(subject, "utf-8").encode()
    mail["Date"] = formatdate(localtime=False)
    mail["Message-ID"] = make_msgid(domain=thread.inbox.partition("@")[2])
    if answered.external_id.startswith("<"):
        mail["In-Reply-To"] = answered.external_id
        mail["References"] = _references(emails, answered)
    return mail


def _references(emails: list[OutreachMessage], answered: OutreachMessage) -> str:
    """The thread's emails by id, ending with the one answered: this is what puts the answer in
    the same thread. In a long thread, the first and the newest ones that fit."""
    ids = [
        one.external_id
        for one in emails
        if one.external_id.startswith("<") and one.external_id != answered.external_id
    ]
    kept = [answered.external_id]
    room = _REFERENCES_LENGTH - len(answered.external_id)
    for id in [*ids[:1], *reversed(ids[1:])]:
        room -= len(id) + 1
        if room < 0:
            break
        kept.append(id)
    return " ".join(id for id in [*ids, answered.external_id] if id in kept)


def _open_smtp(mailbox: Mailbox) -> smtplib.SMTP:
    where = urlsplit(settings.GMAIL_SMTP_URL)
    host, port = where.hostname or "", where.port or 465
    server: smtplib.SMTP | None = None
    try:
        if where.scheme == "smtps":
            # Without a context of ours, Python doesn't check that this is Gmail at all.
            context = ssl.create_default_context()
            server = smtplib.SMTP_SSL(host, port, timeout=_TIMEOUT, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=_TIMEOUT)
        server.login(mailbox.address, mailbox.app_password())
    except Exception as error:
        # Never let out as it is: its trace holds the password, and goes to Sentry.
        if server is not None:
            server.close()
        if isinstance(error, smtplib.SMTPAuthenticationError):
            words = "Gmail refused the app password. Connect the account again on Connections."
        else:
            logger.warning("Signing in to send failed (%s)", type(error).__name__)
            words = "Gmail couldn't be reached."
        raise NotSent(words, may_have_gone=False) from None
    return server
