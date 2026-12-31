"""Instantly (API v2): reading the emails of the outreach campaign, and answering in them.

The key (INSTANTLY_API_KEY) is put on a request as it leaves and nowhere else, so that no
error, log line or variable shown in a crash report holds it."""

import logging
import re
from collections import Counter
from collections.abc import Generator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import escape
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from bs4 import BeautifulSoup
from bs4.element import PreformattedString
from django.conf import settings
from django.db import DataError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.dateparse import parse_datetime

from .errors import MailboxDown, NotSent
from .models import EmailToRetry, Mailbox, OutreachMessage, OutreachThread
from .sent import keep_sent
from .shop_names import shop_domain, shop_name

logger = logging.getLogger(__name__)

# Instantly's ue_type: a campaign's email, a received one, one sent by hand or through the
# API. 4 is scheduled: not sent yet, so not kept.
_CAMPAIGN = 1
_RECEIVED = 2
_BY_HAND = 3
_SENDERS = {
    _CAMPAIGN: OutreachMessage.Sender.JULIAN,
    _RECEIVED: OutreachMessage.Sender.SHOP,
    _BY_HAND: OutreachMessage.Sender.JULIAN,
}
_PAGE = 50
# What a list is asked for: enough to tell which emails we don't have.
_FACTS = "id,thread_id,timestamp_created,ue_type,ai_interest_value"
# Listing emails is held to 20 calls a minute for the whole Instantly account (their docs,
# Dec 22 2026). A new thread takes one, so a check opens at most this many and the next check
# goes on from there: only the very first check, with every old reply, needs more than one.
_NEW_THREADS_A_CHECK = 6
# Each check looks this far back again: Instantly's label (interest) comes a little after the
# email, and an email can turn up just behind a newer one.
_LOOK_BACK = timedelta(minutes=10)

WEBHOOK_PATH = "/api/outreach/instantly-replies/"
WEBHOOK_HEADER = "X-AdForge-Secret"


class InstantlyError(MailboxDown):
    """Instantly didn't do what was asked. Its words are ours and never hold the key."""


class KeyRefused(InstantlyError):
    """The key is wrong or was revoked."""


class NoAnswer(InstantlyError):
    """Instantly couldn't be reached, or took too long."""


class Gone(InstantlyError):
    """Instantly has no such thing."""


class TooManyCalls(InstantlyError):
    """Instantly's limit is reached for now."""


@dataclass(frozen=True)
class State:
    """What the Connections page shows. `problem` says why it is not connected."""

    connected: bool
    problem: str = ""
    inboxes: int = 0
    campaigns: list[str] = field(default_factory=list)


class _WithKey(httpx.Auth):
    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {settings.INSTANTLY_API_KEY}"
        yield request


def _call(method: str, path: str, *, seconds: float = 30.0, **kwargs: Any) -> httpx.Response:
    with httpx.Client(
        base_url=f"{settings.INSTANTLY_URL}/api/v2/", auth=_WithKey(), timeout=seconds
    ) as client:
        return client.request(method, path, **kwargs)


def _ask(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    try:
        response = _call(method, path, **kwargs)
        if response.status_code == 401:
            raise KeyRefused("Instantly refused the key.")
        if response.status_code == 429:
            raise TooManyCalls("Instantly's limit is reached for now.")
        if response.status_code == 404:
            raise Gone("Instantly has no such thing.")
        if response.is_error:
            raise InstantlyError(f"Instantly answered {response.status_code}.")
        answer = response.json()
    except httpx.HTTPError as error:
        raise NoAnswer(f"Instantly didn't answer ({type(error).__name__}).") from None
    except ValueError:
        raise InstantlyError("Instantly's answer couldn't be read.") from None
    if not isinstance(answer, dict):
        raise InstantlyError("Instantly's answer couldn't be read.")
    return answer


def _pages(
    path: str, *, limit: int = 100, seconds: float = 30.0, **params: Any
) -> Iterator[list[dict[str, Any]]]:
    """Each page of a list, asked for only when the one before it is done with. Instantly names
    a next page after the last one too, so a page that isn't full ends the list."""
    params["limit"] = limit
    while True:
        answer = _ask("GET", path, params=params, seconds=seconds)
        items = answer.get("items") or []
        yield items
        after = answer.get("next_starting_after")
        if len(items) < limit or not after:
            return
        params["starting_after"] = after


def has_key() -> bool:
    return bool(settings.INSTANTLY_API_KEY)


def state() -> State:
    if not has_key():
        return State(False, "The server has no Instantly key yet.")
    try:
        inboxes = sum(len(page) for page in _pages("accounts", seconds=10.0))
        campaigns = [
            str(one.get("name", "")) for page in _pages("campaigns", seconds=10.0) for one in page
        ]
    except KeyRefused:
        return State(False, "Instantly refused the key on the server. Put a new one there.")
    except InstantlyError:
        return State(False, "Instantly isn't answering right now. AdForge keeps trying.")
    return State(True, inboxes=inboxes, campaigns=campaigns)


# --- Reading ---


def check(mailbox: Mailbox) -> None:
    """Take in every email since the last check: shops' replies and what Julian wrote by hand.
    The oldest comes first, so a check cut short (a limit, a restart) loses nothing: the next
    one goes on from there. An email that can't be taken in is put aside for try_again, so it
    never holds up the ones behind it."""
    # "manual" is every email but a campaign's own: received ones and ones written by hand
    # (seen on the real account, Dec 22 2026; their docs don't say). Without the bodies, which
    # Instantly may ration by the day: only an email we don't have yet is read whole.
    params: dict[str, Any] = {"email_type": "manual", "sort_order": "asc", "fields": _FACTS}
    if mailbox.read_up_to:
        since = mailbox.read_up_to - _LOOK_BACK
        params["min_timestamp_created"] = since.astimezone(UTC).isoformat()
    started = timezone.now()
    opened = 0
    for page in _pages("emails", limit=_PAGE, **params):
        for listed in page:
            if opened == _NEW_THREADS_A_CHECK:
                break
            opened += _take_in_listed(mailbox, listed)
            got = _time(listed.get("timestamp_created"))
            if got and (mailbox.read_up_to is None or got > mailbox.read_up_to):
                mailbox.read_up_to = got
                mailbox.save(update_fields=["read_up_to"])
        if opened == _NEW_THREADS_A_CHECK:
            break
    mailbox.last_checked_at = started
    mailbox.save(update_fields=["last_checked_at"])


def _take_in_listed(mailbox: Mailbox, listed: dict[str, Any]) -> bool:
    """Take in an email of the list, unless we have it. True when that meant opening a new
    thread, whether or not it worked."""
    email_id = str(listed["id"])
    kept = OutreachMessage.objects.filter(thread__mailbox=mailbox, external_id=email_id).first()
    if kept is not None:
        interest = listed.get("ai_interest_value")
        if interest is not None and interest != kept.interest:
            kept.interest = interest
            kept.save(update_fields=["interest"])
        return False
    if EmailToRetry.objects.filter(mailbox=mailbox, external_id=email_id).exists():
        return False
    opens = not mailbox.threads.filter(external_id=listed.get("thread_id")).exists()
    if opens and listed.get("ue_type") != _RECEIVED:
        return False
    take_in_email(mailbox, email_id)
    return opens


def refresh(thread: OutreachThread) -> None:
    """Take in whatever this thread holds in Instantly that we don't have yet. InstantlyError
    when we still don't have all of it after that."""
    for page in _pages("emails", search=f"thread:{thread.external_id}", fields=_FACTS):
        for listed in page:
            _take_in_listed(thread.mailbox, listed)
            sent = listed.get("ue_type") in _SENDERS
            if sent and not thread.messages.filter(external_id=listed["id"]).exists():
                raise InstantlyError("An email of the thread couldn't be read.")


def take_in_email(mailbox: Mailbox, email_id: str) -> None:
    """Read one email whole and keep it. One that can't be kept as it should is put aside, to
    be tried again; what stops every email (a limit, the key, no answer) is raised."""
    try:
        done = _keep_email(mailbox, _ask("GET", f"emails/{email_id}"))
    except KeyRefused, TooManyCalls, NoAnswer:
        raise
    except Gone:
        # Deleted there: nothing to keep.
        done = True
    except (
        InstantlyError,
        DataError,
        AttributeError,
        IndexError,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        # Not the error's own words: they can hold the shop's.
        logger.error("Instantly's email %s couldn't be kept (%s)", email_id, type(error).__name__)
        done = False
    if done:
        EmailToRetry.objects.filter(mailbox=mailbox, external_id=email_id).delete()
    else:
        EmailToRetry.objects.get_or_create(mailbox=mailbox, external_id=email_id)


def try_again(mailbox: Mailbox) -> None:
    """Take in the emails put aside."""
    for aside in EmailToRetry.objects.filter(mailbox=mailbox):
        take_in_email(mailbox, aside.external_id)


def _keep_email(mailbox: Mailbox, email: dict[str, Any]) -> bool:
    """Keep an email, once. A shop's email in a thread we don't have opens it: then the whole
    thread is kept, Julian's first email included, so a kept thread always starts with it.
    False when it should be looked at again later."""
    thread_id = email.get("thread_id")
    if not thread_id:
        logger.warning("Instantly's email %s is in no thread, so it isn't kept", email["id"])
        return False
    thread = mailbox.threads.filter(external_id=thread_id).first()
    if thread is not None:
        return _keep(thread, email)
    if email.get("ue_type") != _RECEIVED:
        # Taken in with the thread, once the shop answers.
        return True
    listed = [one for page in _pages("emails", search=f"thread:{thread_id}") for one in page]
    others = [
        _ask("GET", f"emails/{one['id']}") if one.get("body_fallback_reason") else one
        for one in listed
        if one["id"] != email["id"]
    ]
    facts = _thread_facts(email)
    with transaction.atomic():
        thread, _ = OutreachThread.objects.get_or_create(
            mailbox=mailbox, external_id=thread_id, defaults=facts
        )
        for one in others:
            if not _keep(thread, one):
                EmailToRetry.objects.get_or_create(mailbox=mailbox, external_id=one["id"])
        return _keep(thread, email)


def _keep(thread: OutreachThread, email: dict[str, Any]) -> bool:
    """Keep an email of this thread. False when it is only scheduled, or came with only a part
    of its words (what there is, is kept): Instantly is asked again later."""
    sender = _SENDERS.get(email.get("ue_type") or 0)
    if sender is None:
        return False
    text = email_text(email.get("body") or {})
    whole = not email.get("body_fallback_reason")
    from_shop = sender == OutreachMessage.Sender.SHOP
    message, is_new = OutreachMessage.objects.get_or_create(
        thread=thread,
        external_id=email["id"],
        defaults={
            "sender": sender,
            "text": text,
            "at": _time(email.get("timestamp_email")) or timezone.now(),
            "pile": OutreachThread.Pile.NOT_SORTED if from_shop else "",
            "interest": email.get("ai_interest_value"),
        },
    )
    if not is_new and whole and message.text != text:
        message.text = text
        message.links_checked_at = None
        if message.pile == OutreachThread.Pile.OTHER:
            # Sorted on a part of its words. A no found there stays one.
            message.pile = OutreachThread.Pile.NOT_SORTED
        message.save(update_fields=["text", "pile", "links_checked_at"])
    return whole


def _thread_facts(email: dict[str, Any]) -> dict[str, Any]:
    """The thread's shop, from Instantly's lead and this email of the shop's."""
    shop_email = email.get("lead") or email.get("from_address_email") or ""
    lead = _lead(shop_email, email.get("campaign_id"))
    # For a shop at a public mail service, Instantly puts its whole email address here.
    website = shop_domain(lead.get("company_domain") or shop_email)
    sender_name = str((email.get("from_address_json") or [{}])[0].get("name") or "")
    payload = {str(k).lower(): v for k, v in (lead.get("payload") or {}).items()}
    where = {"thread_search": f"thread:{email['thread_id']}"}
    if email.get("organization_id"):
        where["selected_wks"] = email["organization_id"]
    facts = {
        "inbox": email.get("eaccount") or "",
        "shop_email": shop_email,
        "shop_name": (lead.get("company_name") or shop_name(sender_name, shop_email, website))[
            :200
        ],
        "website": website[:255],
        "product_name": str(payload.get("product") or "")[:300],
        # The address Instantly's own page reads a thread from (its code, Dec 22 2026).
        "open_url": f"https://app.instantly.ai/app/unibox?{urlencode(where)}",
        "subject": (email.get("subject") or "")[:998],
    }
    return {name: _clean(value) for name, value in facts.items()}


def _lead(shop_email: str, campaign_id: str | None) -> dict[str, Any]:
    """Instantly's lead for this shop, the one of this campaign first; empty when it was
    deleted there."""
    found = _ask("POST", "leads/list", json={"contacts": [shop_email], "limit": 100})
    leads: list[dict[str, Any]] = found.get("items") or []
    return next(
        (one for one in leads if one.get("campaign") == campaign_id), leads[0] if leads else {}
    )


def _time(value: object) -> datetime | None:
    return parse_datetime(value) if isinstance(value, str) else None


def email_text(body: dict[str, Any]) -> str:
    """An email's words. One that came only as HTML gets its line breaks, and a link whose
    address isn't in its own words gets the address behind it."""
    text = body.get("text") or ""
    if not text.strip():
        text = _from_html(body.get("html") or "")
    return _clean(text).replace("\r\n", "\n").strip()


def _clean(words: str) -> str:
    """Without the NUL character, which the database refuses."""
    return words.replace("\x00", "")


def _from_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["head", "style", "script"]):
        tag.decompose()
    for hidden in soup.find_all(string=lambda words: isinstance(words, PreformattedString)):
        # Comments, the doctype and their like.
        hidden.extract()
    for words in soup.find_all(string=True):
        words.replace_with(re.sub(r"\s+", " ", words))
    for link in soup.find_all("a", href=True):
        address = str(link["href"])
        if address.startswith("http") and address not in link.get_text():
            link.append(f" ({address})")
    for tag in soup.find_all("br"):
        # The one line break that stands for an empty line in <div><br></div> is the div's own.
        box = tag.parent
        alone = box is not None and box.name in _BLOCKS and not box.get_text(strip=True)
        tag.replace_with("" if alone else "\n")
    for tag in soup.find_all(_BLOCKS):
        tag.append("\n")
    lines = [line.strip() for line in soup.get_text().split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines))


_BLOCKS = ["p", "div", "li", "tr", "blockquote", "h1", "h2", "h3", "h4"]


# --- Answering ---

# A web address with its "https://", without what may follow it with no space: a full stop, a
# bracket, a long dash, a comma and the next address.
_ADDRESS = re.compile(
    r"""(https?://(?:(?!,https?://)[^\s<>"“”‘’—–])*[\w/=&#%~+$@-])""",  # noqa: RUF001
    re.IGNORECASE,
)


def email_html(text: str) -> str:
    """The same words as HTML, each web address a link: not every mail app makes one itself."""
    words = [
        f'<a href="{escape(part)}">{escape(part)}</a>' if at % 2 else escape(part)
        for at, part in enumerate(_ADDRESS.split(text))
    ]
    return "".join(words).replace("\n", "<br/>")


def reply(thread: OutreachThread, text: str, to: OutreachMessage | None = None) -> OutreachMessage:
    """Send this text as Julian's reply to the email `to`, the shop's newest without one, from
    the inbox the thread is in.
    Never tried twice by itself: a second try could be a second email."""
    # Never one of Julian's: the answer goes to whoever wrote the email it answers.
    answered = to or thread.messages.filter(sender=OutreachMessage.Sender.SHOP).last()
    if answered is None:
        raise NotSent("This thread has no email of the shop's to answer.", may_have_gone=False)
    subject = thread.subject
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    asked = {
        "reply_to_uuid": answered.external_id,
        "eaccount": thread.inbox,
        "subject": subject,
        "body": {"text": text, "html": email_html(text)},
    }
    try:
        response = _call("POST", "emails/reply", json=asked, seconds=60.0)
    except httpx.ConnectError, httpx.ConnectTimeout:
        raise NotSent("Instantly couldn't be reached.", may_have_gone=False) from None
    except httpx.HTTPError:
        raise NotSent("Instantly didn't say if the email went.", may_have_gone=True) from None
    try:
        sent = response.json()
    except ValueError:
        sent = {}
    if response.is_error:
        unknown = response.status_code >= 500 or bool(sent.get("send_outcome_unknown"))
        raise NotSent(f"Instantly answered {response.status_code}.", may_have_gone=unknown)
    if not sent.get("id"):
        raise NotSent("Instantly didn't say if the email went.", may_have_gone=True)
    at = _time(sent.get("timestamp_email")) or timezone.now()
    return keep_sent(thread, sent["id"], text, at)


def sent_since(thread: OutreachThread, since: datetime) -> tuple[int, int]:
    """How many emails went out since then from the inbox this thread is in, and how many of them
    were no campaign's own."""
    pages = _pages(
        "emails",
        eaccount=thread.inbox,
        min_timestamp_created=since.astimezone(UTC).isoformat(),
        fields="id,ue_type",
    )
    kinds = [one.get("ue_type") for page in pages for one in page]
    sent = [kind for kind in kinds if _SENDERS.get(kind or 0) == OutreachMessage.Sender.JULIAN]
    return len(sent), sum(kind != _CAMPAIGN for kind in sent)


def sent_beside_campaigns(since: datetime) -> Counter[str]:
    """How many emails went out since then from each inbox, by hand or through us, by the inbox's
    address in small letters. One list for them all."""
    pages = _pages(
        "emails",
        email_type="manual",  # Every email but a campaign's, as in check().
        min_timestamp_created=since.astimezone(UTC).isoformat(),
        fields="id,eaccount,ue_type",
    )
    return Counter(
        str(one.get("eaccount")).lower()
        for page in pages
        for one in page
        if one.get("ue_type") == _BY_HAND
    )


def campaign_limit(inbox: str) -> int | None:
    """How many of its campaigns' emails may go from this inbox a day. None: as many as they like.
    Emails sent by hand or by us aren't counted in it."""
    limit = _ask("GET", f"accounts/{quote(inbox, safe='@')}").get("daily_limit")
    return None if limit is None else int(limit)


def set_campaign_limit(inbox: str, limit: int | None) -> None:
    _ask("PATCH", f"accounts/{quote(inbox, safe='@')}", json={"daily_limit": limit})


# --- Being told at once ---


def _webhook_secret() -> str:
    """What proves a call came from the webhook we registered: made from the server's own
    secret, sent in a header, which, unlike an address, no web server writes to its log."""
    return salted_hmac("outreach.instantly", "webhook", algorithm="sha256").hexdigest()


def is_from_instantly(given: str) -> bool:
    return constant_time_compare(given, _webhook_secret())


def keep_webhook() -> None:
    """Have Instantly tell this machine about each new reply. Instantly stops a webhook whose
    calls keep failing (a long outage, or a new server secret), so a stopped one is made anew.
    Other machines' webhooks are left alone."""
    if not settings.PUBLIC_APP_URL.startswith("https://"):
        return
    address = f"{settings.PUBLIC_APP_URL.rstrip('/')}{WEBHOOK_PATH}"
    ours = [
        hook
        for page in _pages("webhooks")
        for hook in page
        if hook.get("target_hook_url") == address
    ]
    if any(hook.get("status") != -1 for hook in ours):
        return
    for hook in ours:
        _ask("DELETE", f"webhooks/{hook['id']}")
    _ask(
        "POST",
        "webhooks",
        json={
            "name": "AdForge",
            "target_hook_url": address,
            "event_type": "reply_received",
            "headers": {WEBHOOK_HEADER: _webhook_secret()},
        },
    )
