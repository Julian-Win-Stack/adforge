"""Gmail, one account at a time, with an app password: finding the outreach threads, reading
them over IMAP, and answering in them over SMTP.

Only outreach threads are opened: those whose first email this account sent and says "video ad"
or "video ads". Gmail's own search finds them; of every other email nothing but its thread's
number is asked for, never its sender, subject or words. Nothing is marked read or changed.
One more search asks Gmail for emails from the shops of those threads, as a shop's answer can sit
in a Gmail thread of its own. What it finds is opened, and kept only when it is such an answer.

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
from datetime import UTC, datetime, timedelta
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
from django.db.models import Max, Min
from django.utils import timezone

from .chats import own_sites
from .errors import MailboxDown, NotSent
from .instantly import email_text
from .models import EmailToRetry, Mailbox, OutreachMessage, OutreachThread, SideThread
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
# How many shops one search for replies asks for.
_SENDERS_A_SEARCH = 25
# An address or a site that can stand in Gmail's search as it is.
_SEARCHABLE = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`|~@-]+")
_RE = re.compile(r"^(?:\s*re\s*:)+\s*", re.IGNORECASE)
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
        # Emails from shops found to answer no thread, so that they are opened once.
        self.no_replies: set[str] = set()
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
        # As far back as we wrote to it: one that couldn't be read before may still be a no.
        its_shop = [one for one in _written_to(mailbox) if one.thread == thread]
        keys = [_reply_key(inbox, uid) for uid in _find_replies(mailbox, inbox, its_shop, None)]
        ids = [thread.external_id, *thread.side_threads.values_list("external_id", flat=True)]
        for thread_id in ids:
            for uid in inbox.search("X-GM-THRID", thread_id):
                _take_in(mailbox, inbox, uid, thread_id)
                keys.append(_email_key(inbox, uid))
        if mailbox.to_retry.filter(external_id__in=keys).exists():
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
        # The replies put aside are known by their old numbers: all are looked for again.
        mailbox.replies_searched_at = None
        mailbox.save(update_fields=["replies_searched_at"])
        inbox.tried_again_at = None
    else:
        start = mailbox.next_uid
    now = time.monotonic()
    slow_round = inbox.tried_again_at is None or now - inbox.tried_again_at > _RETRY_SECONDS
    if slow_round:
        inbox.tried_again_at = now
        _try_again(mailbox, inbox)
    followed = _followed(mailbox)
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
        if not _still_connected(mailbox):
            return
        _follow(mailbox, inbox, thread_id, uids)
    mailbox.all_searched_at = mailbox.all_searched_at or started
    mailbox.last_checked_at = started
    mailbox.problem = ""
    mailbox.save(update_fields=["all_searched_at", "last_checked_at", "problem"])
    if slow_round:
        try:
            _find_replies(mailbox, inbox, _written_to(mailbox), mailbox.replies_searched_at)
        except GmailError:
            if not _still_connected(mailbox):
                return
            # On a dead connection this fails too, and Connections says so.
            inbox.look()
            # Gmail refused only the search: all else is taken in by now, and goes on. The next
            # round looks this far back again.
            logger.error("Gmail's search for shops' replies failed for mailbox %s", mailbox.pk)
        else:
            mailbox.replies_searched_at = started
            mailbox.save(update_fields=["replies_searched_at"])


def _still_connected(mailbox: Mailbox) -> bool:
    return Mailbox.objects.filter(
        pk=mailbox.pk, app_password_encrypted=mailbox.app_password_encrypted
    ).exists()


def _followed(mailbox: Mailbox) -> set[str]:
    """The Gmail threads whose emails are taken in."""
    return {
        *mailbox.threads.values_list("external_id", flat=True),
        *mailbox.side_threads.values_list("external_id", flat=True),
    }


def _is_followed(mailbox: Mailbox, thread_id: str) -> bool:
    """Asked afresh for each email found: the one before can have brought its thread in."""
    return (
        mailbox.threads.filter(external_id=thread_id).exists()
        or mailbox.side_threads.filter(external_id=thread_id).exists()
    )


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
            side = mailbox.side_threads.filter(external_id=thread_id).first()
            thread = side.thread if side else mailbox.threads.get(external_id=thread_id)
            _keep(mailbox, thread, email, side)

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
        elif kind == "reply":
            _take_in_reply(mailbox, inbox, int(uid), thread_id, _written_to(mailbox))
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


def _says_video_ad(words: str) -> bool:
    return _SAYS_IT.search(" ".join(words.lower().split())) is not None


def _begin(mailbox: Mailbox, inbox: Inbox, thread_id: str, first: Email, later: list[int]) -> bool:
    """Keep a new thread with its first email. False when it is no outreach thread. Its later
    emails are put aside in the same go, so that a check cut short doesn't lose them."""
    # Gmail's search can be looser than its words: look for the phrase ourselves.
    says_it = _says_video_ad(f"{first.subject} {first.text}")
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


# --- Replies outside their thread ---


@dataclass(frozen=True)
class _WrittenTo:
    """A followed thread, and who its shop writes from: addresses, and sites that are its own."""

    thread: OutreachThread
    since: datetime
    senders: frozenset[str]

    def wrote(self, address: str) -> bool:
        names = address.rpartition("@")[2].split(".")
        sites = {".".join(names[start:]) for start in range(len(names))}
        return not self.senders.isdisjoint({address, *sites})


def _written_to(mailbox: Mailbox) -> list[_WrittenTo]:
    """The threads whose shop may still answer, the oldest first."""
    answers: dict[int, set[str]] = {}
    for pk, address in OutreachMessage.objects.filter(thread__mailbox=mailbox).values_list(
        "thread_id", "answer_to"
    ):
        if address:
            answers.setdefault(pk, set()).add(address.lower())
    threads = mailbox.threads.filter(never_write=False).annotate(since=Min("messages__at"))
    found = []
    for thread in threads.exclude(since=None).order_by("since"):
        # Anyone can write from a public mail service: there, only the shop's own address counts.
        senders = own_sites(thread.website, thread.shop_email) or {thread.shop_email.lower()}
        senders |= answers.get(thread.pk, set())
        found.append(_WrittenTo(thread, thread.since, frozenset(senders)))
    return found


def _find_replies(
    mailbox: Mailbox, inbox: Inbox, shops: list[_WrittenTo], searched: datetime | None
) -> list[int]:
    """Look for emails of these shops in Gmail threads that aren't followed, and take in those
    that answer us. The emails looked at: since shortly before the last search, `searched`, or
    since we first wrote to the shop without one."""
    asked: dict[str, datetime] = {}
    for shop in shops:
        for sender in sorted(shop.senders):
            if _SEARCHABLE.fullmatch(sender):
                asked.setdefault(sender, shop.since)
    everyone = _written_to(mailbox)
    looked_at = []
    for some in batched(asked.items(), _SENDERS_A_SEARCH, strict=False):
        if not _still_connected(mailbox):
            raise GmailError("The account was removed or connected again.")
        since = min(at for _, at in some)
        if searched:
            since = max(since, searched - _LOOK_BACK)
        senders = " ".join(f"from:{sender}" for sender, _ in some)
        uids = inbox.search("X-GM-RAW", f'"{{{senders}}} after:{int(since.timestamp())}"')
        for part in batched(uids, _UIDS_A_CALL, strict=False):
            for uid, thread_id in inbox.thread_ids(",".join(map(str, part))).items():
                if _email_key(inbox, uid) in inbox.no_replies or _is_followed(mailbox, thread_id):
                    continue
                looked_at.append(uid)
                _take_in_reply(mailbox, inbox, uid, thread_id, everyone)
    return looked_at


def _reply_key(inbox: Inbox, uid: int) -> str:
    return f"reply {inbox.numbering}:{uid}"


def _take_in_reply(
    mailbox: Mailbox, inbox: Inbox, uid: int, thread_id: str, shops: list[_WrittenTo]
) -> None:
    """Take in the whole Gmail thread of this email, if the email answers one of our threads."""

    def work() -> None:
        email = inbox.email(uid)
        thread = _answered(mailbox, email, shops) if email else None
        if email is None or thread is None or _begins_outreach(inbox, uids[0]):
            inbox.no_replies.add(_email_key(inbox, uid))
            return
        SideThread.objects.get_or_create(
            mailbox=mailbox,
            external_id=thread_id,
            defaults={"thread": thread, "subject": email.subject[:998]},
        )
        # All in the same go, so that a check cut short loses none.
        for one in uids:
            EmailToRetry.objects.get_or_create(mailbox=mailbox, external_id=_email_key(inbox, one))
        later.extend(uids)

    later: list[int] = []
    if _is_followed(mailbox, thread_id):
        # The last email looked at brought it in, or it was followed since it was put aside.
        EmailToRetry.objects.filter(mailbox=mailbox, external_id=_reply_key(inbox, uid)).delete()
        return
    uids = inbox.search("X-GM-THRID", thread_id) or [uid]
    _done(mailbox, _reply_key(inbox, uid), work)
    for one in later:
        _take_in(mailbox, inbox, one, thread_id)


def _answered(mailbox: Mailbox, email: Email, shops: list[_WrittenTo]) -> OutreachThread | None:
    """The thread this email answers. A shop's newsletter answers none: an answer has a thread's
    subject, or says what our first email does. Of several threads with the shop, one with the
    email's subject goes first, then the one Julian wrote in last before the email came."""
    if email.was_sent or email.from_address == mailbox.address.lower():
        return None
    subject = _bare(email.subject)
    says_it = _says_video_ad(email.text)
    fits: dict[int, tuple[bool, OutreachThread]] = {}
    for shop in shops:
        if shop.wrote(email.from_address) and shop.since < email.at:
            ours = _bare(shop.thread.subject)
            same = bool(ours) and f" {ours} " in f" {subject} "
            if same or says_it:
                fits[shop.thread.pk] = same, shop.thread
    if not fits:
        return None
    wrote = dict(
        OutreachMessage.objects.filter(
            thread__in=fits, sender=OutreachMessage.Sender.JULIAN, at__lt=email.at
        )
        .values_list("thread")
        .annotate(Max("at"))
    )
    never = datetime.min.replace(tzinfo=UTC)
    return max(fits.values(), key=lambda fit: (fit[0], wrote.get(fit[1].pk, never)))[1]


def _bare(subject: str) -> str:
    """A subject's words alone, without the "Re:" before them."""
    return " ".join(re.findall(r"\w+", _RE.sub("", subject).casefold()))


def _begins_outreach(inbox: Inbox, uid: int) -> bool:
    """Whether this email is a first one of ours that _follow is about to find: its thread is an
    outreach thread of its own."""
    first = inbox.email(uid)
    if first is None or not first.was_sent or inbox.is_answer(uid):
        return False
    return _says_video_ad(f"{first.subject} {first.text}")


# --- What a thread's emails say ---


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


def _keep(
    mailbox: Mailbox, thread: OutreachThread, email: Email, side: SideThread | None = None
) -> None:
    """Keep an email of a followed thread, once. `side`: the other Gmail thread it sits in."""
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
                "side_thread": side,
            },
        )
        return
    # "Not delivered" comes from Gmail itself: nobody to answer, and no shop's name.
    from_a_person = not re.match(r"(mailer-daemon|postmaster)@", email.from_address)
    from_shop = thread.messages.filter(sender=OutreachMessage.Sender.SHOP)
    if from_a_person and not from_shop.exclude(answer_to="").exists():
        thread.shop_name = shop_name(email.from_name, thread.shop_email, thread.website)[:200]
        thread.save(update_fields=["shop_name"])
    kept, is_new = OutreachMessage.objects.get_or_create(
        thread=thread,
        external_id=email.id,
        defaults={
            "sender": OutreachMessage.Sender.SHOP,
            "text": email.text,
            "at": email.at,
            "pile": OutreachThread.Pile.NOT_SORTED,
            "answer_to": (email.reply_to or email.from_address)[:254] if from_a_person else "",
            "side_thread": side,
        },
    )
    if is_new and from_shop.last() == kept:
        holds_it = side.external_id if side else thread.external_id
        thread.open_url = open_url(mailbox.address, holds_it)
        thread.save(update_fields=["open_url"])


# --- Answering ---


def reply(thread: OutreachThread, text: str, to: OutreachMessage | None = None) -> OutreachMessage:
    """Send this text as Julian's reply to the email `to`, the shop's newest without one, from
    the thread's account. Gmail puts it in Sent by itself. Never tried twice by itself: a
    second try could be a second email."""
    answered = _to_answer(thread, to)
    mail = _written(thread, text, answered)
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
    return keep_sent(thread, mail["Message-ID"], text, timezone.now(), answered.side_thread)


def sent_since(thread: OutreachThread, since: datetime) -> tuple[int, int]:
    """How many emails this account sent since then, twice: no campaign sends from Gmail. None of
    them is opened."""
    mailbox = thread.mailbox
    with Inbox(mailbox.address, mailbox.app_password()) as inbox:
        sent = len(inbox.search("X-GM-RAW", f'"in:sent after:{int(since.timestamp())}"'))
    return sent, sent


def _to_answer(thread: OutreachThread, to: OutreachMessage | None) -> OutreachMessage:
    """The email an answer goes out under: `to`, else the shop's newest from a person, else the
    newest. A helpdesk's "we got your email" in a thread of its own is never that one."""
    if to and not (to.side_thread and (to.pile == OutreachThread.Pile.MACHINE or not to.answer_to)):
        return to
    emails = list(thread.messages.select_related("side_thread"))
    from_people = [
        one for one in emails if one.answer_to and one.pile != OutreachThread.Pile.MACHINE
    ]
    others = [
        one
        for one in emails
        if one.side_thread is None or one.sender == OutreachMessage.Sender.JULIAN
    ]
    if not others and not from_people:
        raise NotSent("This thread has no email to answer.", may_have_gone=False)
    return (from_people or others)[-1]


def _written(thread: OutreachThread, text: str, answered: OutreachMessage) -> MIMEText:
    side = answered.side_thread
    # Another Gmail thread's emails among the references could pull the answer into that one.
    emails = list(thread.messages.filter(side_thread=side))
    letters = Charset("utf-8")
    letters.body_encoding = QP
    mail = MIMEText(text, "plain", letters)  # type: ignore[arg-type]  # typeshed says str only
    mail["From"] = formataddr((thread.mailbox.sender_name, thread.inbox))
    mail["To"] = answered.answer_to or thread.shop_email
    subject = _RE.sub("", side.subject) if side else thread.subject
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
