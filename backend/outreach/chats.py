"""Which shop a chat's ads are for (ticket #2020). Julian names the chats he makes for shops
with the link of that shop's email thread, so that link decides; without one, the product
page's site does. Staff pick the shop by hand when neither says one shop."""

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote, unquote, urlsplit
from uuid import UUID

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q, QuerySet

from chat.ad_links import newest_ad_files
from chat.models import Attachment, Session, SharedVideo, StaffNote
from jobs.models import ProducedItem
from jobs.page import site_of

from .models import Draft, Mailbox, OutreachMessage, OutreachThread, ShopChat
from .shop_names import is_shared_site, shop_domain

# The two shapes of a thread's link, with any words around it.
_INSTANTLY = re.compile(r"app\.instantly\.ai/app/unibox/([^\s?#/&]+)", re.IGNORECASE)
_GMAIL = re.compile(r"mail\.google\.com/mail/[^\s#]*#[^\s/]+/([0-9a-f]{16})\b", re.IGNORECASE)
_GMAIL_ACCOUNT = re.compile(r"[?&]authuser=([^&#\s]+)", re.IGNORECASE)
_WATCH = re.compile(r"/watch/([\w-]+)")

LeftOut = ShopChat.LeftOut


@dataclass(frozen=True)
class Match:
    """The email threads a chat may be for. One: it is that shop's. `named` says a link in its
    name or note led there, `by_hand` that staff picked it."""

    threads: tuple[int, ...] = ()
    named: bool = False
    by_hand: bool = False

    @property
    def thread(self) -> int | None:
        return self.threads[0] if len(self.threads) == 1 else None


class Shops:
    """Every outreach thread, by its own id and by its shop's site, read once for many chats."""

    def __init__(self) -> None:
        self._by_id: dict[tuple[str, str], list[tuple[str, int]]] = defaultdict(list)
        self._by_site: dict[str, set[int]] = defaultdict(set)
        for pk, kind, address, external_id, website, email in OutreachThread.objects.values_list(
            "pk", "mailbox__kind", "mailbox__address", "external_id", "website", "shop_email"
        ):
            self._by_id[kind, external_id].append((address.lower(), pk))
            for site in _own_sites(website, email):
                self._by_site[site].add(pk)

    def of(self, session: Session) -> Match:
        """The threads this chat may be for. Needs its shop_chat, staff_note and product."""
        chat: ShopChat | None = getattr(session, "shop_chat", None)
        if chat is not None and chat.thread_id is not None:
            return Match((chat.thread_id,), by_hand=True)
        note = getattr(session, "staff_note", None)
        named = self._named(f"{session.name}\n{note.text if note else ''}")
        if named is not None:
            return Match(tuple(sorted(named)), named=True)
        product = getattr(session, "product", None)
        return Match(tuple(sorted(self._selling_on(product.product_url if product else ""))))

    def same_shop(self, thread: OutreachThread) -> set[int]:
        """This thread and every other with its shop: written to at the same address, or with
        the same site of its own."""
        written_to = OutreachThread.objects.filter(shop_email__iexact=thread.shop_email)
        sites = _own_sites(thread.website, thread.shop_email)
        return {thread.pk, *written_to.values_list("pk", flat=True)}.union(
            *(self._by_site.get(site, set()) for site in sites)
        )

    def _named(self, words: str) -> set[int] | None:
        """The threads whose links are in these words; None when they hold no such link."""
        instantly = [unquote(one) for one in _INSTANTLY.findall(words)]
        gmail = list(_GMAIL.finditer(words))
        if not instantly and not gmail:
            return None
        found = {pk for one in instantly for _, pk in self._by_id[Mailbox.Kind.INSTANTLY, one]}
        for link in gmail:
            # Gmail's own number for the thread, which the link writes in hex.
            holders = self._by_id[Mailbox.Kind.GMAIL, str(int(link[1], 16))]
            account = _GMAIL_ACCOUNT.search(link[0])
            address = unquote(account[1]).lower() if account else ""
            found |= {pk for owner, pk in holders if "@" not in address or owner == address}
        return found

    def _selling_on(self, page: str) -> set[int]:
        """The threads with the shop whose site this page is on, "shop.brand.com" being on
        "brand.com" too."""
        names = _site(page).split(".")
        for start in range(len(names) - 1):
            if found := self._by_site.get(".".join(names[start:])):
                return found
        return set()


def _own_sites(website: str, email: str) -> set[str]:
    """The sites that are this shop's alone."""
    sites = {_site(website), _site(shop_domain(email))}
    return {site for site in sites if site and not is_shared_site(site)}


def is_own_page(thread: OutreachThread, page: str) -> bool:
    """Whether this page is on a site that is the thread's shop's alone."""
    site = _site(page)
    return any(
        site == own or site.endswith(f".{own}")
        for own in _own_sites(thread.website, thread.shop_email)
    )


def _site(address: str) -> str:
    try:
        return site_of(urlsplit(address if "://" in address else f"https://{address}"))
    except ValueError:
        return ""


def made_by_staff() -> QuerySet[Session]:
    """The chats that can be for a shop: staff's own (one from before accounts has no owner).
    A shop's chats in its own account are never sent to it."""
    return Session.objects.filter(
        Q(owner__is_staff=True) | Q(owner=None), deleted_at=None
    ).select_related("owner", "shop_chat", "staff_note", "product")


def for_shop(threads: Iterable[OutreachThread], shops: Shops) -> Session | None:
    """A chat staff made that is for the shop of these threads, or may be, whatever its status."""
    listed = list(threads)
    ids = {thread.pk for thread in listed}
    likely = made_by_staff().filter(_may_be_for(listed))
    return next((one for one in likely if ids.intersection(shops.of(one).threads)), None)


def of_shops_own(threads: Iterable[OutreachThread]) -> Session | None:
    """A chat on the site of these threads' shop that an account of a shop made: it signed up
    without its own link. Also a chat it deleted since."""
    listed = list(threads)
    on_site = Q()
    for thread in listed:
        on_site |= _on_its_site(thread)
    if not on_site:
        return None
    found = (
        Session.objects.filter(on_site, owner__in=User.objects.filter(is_staff=False))
        .select_related("product")
        .order_by("-created_at")
    )
    return next(
        (
            one
            for one in found
            if any(is_own_page(thread, one.product.product_url) for thread in listed)
        ),
        None,
    )


@dataclass(frozen=True)
class Video:
    """The newest finished video of one ad."""

    file: str
    ad: int
    finished_at: datetime


@dataclass
class Chat:
    """One chat of a shop, and the finished ads the shop has not been emailed yet."""

    session: Session
    ready: bool
    left_out: str
    # Its status says Already sent.
    sent: bool
    videos: list[Video] = field(default_factory=list)
    emailed: int = 0

    @property
    def counts(self) -> bool:
        """Whether its ads wait to go in the shop's email."""
        return self.ready and not self.left_out and bool(self.videos)


def of_thread(thread: OutreachThread, shops: Shops) -> list[Chat]:
    """The thread's chats, newest first."""
    # A second thread with the shop can come in later, and the chat then fits both. Its email
    # that already waits, maybe with Julian's own words, stays where it is.
    drafted = set(
        Session.objects.filter(
            shop_drafts__thread=thread, shop_drafts__state=Draft.State.WAITING
        ).values_list("pk", flat=True)
    )

    def is_its(session: Session) -> bool:
        match = shops.of(session)
        return match.thread == thread.pk or (session.pk in drafted and thread.pk in match.threads)

    sessions = [
        one
        for one in made_by_staff().filter(_may_be_for([thread])).order_by("-created_at", "pk")
        if is_its(one)
    ]
    return _with_videos(sessions, thread)


def _may_be_for(threads: Iterable[OutreachThread]) -> Q:
    """A wide net for the chats of these threads. `Shops.of` decides."""
    may_be = Q(pk__in=[])
    for thread in threads:
        may_be |= Q(shop_chat__thread=thread) | _on_its_site(thread)
        own_id = thread.external_id
        if thread.mailbox.kind == Mailbox.Kind.GMAIL and own_id.isdecimal():
            own_id = f"{int(own_id):016x}"
        for written in {own_id, quote(own_id, safe="")}:
            may_be |= Q(name__icontains=written) | Q(staff_note__text__icontains=written)
    return may_be


def _on_its_site(thread: OutreachThread) -> Q:
    """A wide net again: the chats whose product page may be on the shop's own site."""
    on_site = Q()
    for site in _own_sites(thread.website, thread.shop_email):
        on_site |= Q(product__product_url__icontains=site)
    return on_site


def _with_videos(sessions: list[Session], thread: OutreachThread | None) -> list[Chat]:
    # chat.notes tells this module of a status change.
    from chat.notes import ALREADY_SENT, ready_sessions

    ready = {one.pk for one in ready_sessions().filter(pk__in=[one.pk for one in sessions])}
    done = set(
        StaffNote.objects.filter(
            session__in=sessions, statuses__name__iexact=ALREADY_SENT
        ).values_list("session_id", flat=True)
    )
    newest = newest_ad_files(sessions)
    files = [file for ads in newest.values() for file in ads]
    made = {
        item.file: item
        for item in ProducedItem.objects.filter(
            file__in=files, kind=ProducedItem.Kind.FINISHED_AD, job__session__in=sessions
        )
        .select_related("job")
        .order_by("pk")
    }
    # A video the chat never showed has no link to send (chat.ad_links.shared_videos).
    shown = set(
        Attachment.objects.filter(
            file__in=files,
            message__session__in=sessions,
            message__role="agent",
            kind=Attachment.Kind.VIDEO,
        ).values_list("file", flat=True)
    )
    emailed = (
        set(emailed_links(thread).values_list("attachment__file", flat=True)) if thread else set()
    )
    found = []
    for session in sessions:
        mine = [file for file in newest.get(session.pk, []) if file in shown]
        chat: ShopChat | None = getattr(session, "shop_chat", None)
        found.append(
            Chat(
                session,
                ready=session.pk in ready,
                left_out=chat.left_out if chat else "",
                sent=session.pk in done,
                videos=[
                    Video(file, made[file].job.number, made[file].created_at)
                    for file in mine
                    if file not in emailed
                ],
                emailed=sum(file in emailed for file in mine),
            )
        )
    return found


def emailed_links(thread: OutreachThread) -> QuerySet[SharedVideo]:
    """The shared links Julian emailed in this thread, by hand or from here."""
    return links_in(
        thread.messages.filter(
            sender=OutreachMessage.Sender.JULIAN, text__contains="/watch/"
        ).values_list("text", flat=True)
    )


def watch_tokens(text: str) -> list[str]:
    """The codes of the shared links in an email."""
    return _WATCH.findall(text)


def links_in(texts: Iterable[str]) -> QuerySet[SharedVideo]:
    tokens = {token for text in texts for token in watch_tokens(text)}
    return SharedVideo.objects.filter(token__in=tokens)


def thread_of_link(link: SharedVideo) -> OutreachThread | None:
    """The one shop this shared video is for: the thread it was emailed in, else its chat's.
    None when those name different shops: Julian showed one shop's video to another, and its
    page must not lead to an account that isn't the viewer's."""
    return shops_of_links([link])[link.pk].thread


@dataclass(frozen=True)
class LinkShop:
    """The thread of `thread_of_link`; with none, `several` says more than one fits the video,
    and `fits` which. `emailed`: it was emailed in every one of them."""

    thread: OutreachThread | None = None
    several: bool = False
    fits: tuple[OutreachThread, ...] = ()
    emailed: bool = False


def shops_of_links(links: Iterable[SharedVideo], shops: Shops | None = None) -> dict[int, LinkShop]:
    """Whose video each of many links is, by the link's id. Three queries, when the links come
    with their session's shop_chat, staff_note and product; two with `shops` read already."""
    listed = list(links)
    if not listed:
        return {}
    written = f"/watch/{listed[0].token}" if len(listed) == 1 else "/watch/"
    emailed: dict[str, set[int]] = defaultdict(set)
    for thread_id, text in OutreachMessage.objects.filter(
        sender=OutreachMessage.Sender.JULIAN, text__contains=written
    ).values_list("thread_id", "text"):
        for token in watch_tokens(text):
            emailed[token].add(thread_id)
    shops = shops or Shops()
    of_chat = {link.pk: shops.of(link.attachment.message.session) for link in listed}
    named = {pk for match in of_chat.values() for pk in match.threads}
    threads = (
        OutreachThread.objects.select_related("mailbox")
        .filter(pk__in=named.union(*(emailed[link.token] for link in listed)))
        .in_bulk()
    )
    found = {}
    for link in listed:
        match = of_chat[link.pk]
        its = [threads[pk] for pk in (match.thread, *sorted(emailed[link.token])) if pk in threads]
        if len({thread.shop_email.lower() for thread in its}) == 1:
            # The last it was emailed in, else its chat's.
            found[link.pk] = LinkShop(its[-1], fits=(its[-1],))
        else:
            may_be = its or [threads[pk] for pk in match.threads if pk in threads]
            found[link.pk] = LinkShop(
                several=bool(its) or len(match.threads) > 1,
                fits=tuple(may_be),
                emailed={thread.pk for thread in may_be} <= emailed[link.token],
            )
    return found


def waiting_threads(shops: Shops) -> list[int]:
    """The threads with a chat that is ready to send."""
    from chat.notes import ready_sessions

    ready = made_by_staff().filter(pk__in=ready_sessions().values("pk"))
    return sorted({thread for one in ready if (thread := shops.of(one).thread) is not None})


def one(session_id: UUID | str, shops: Shops) -> tuple[Chat, Match] | None:
    """One chat and what it matches; None for a shop's own chat or a hidden one."""
    session = made_by_staff().filter(pk=session_id).first()
    if session is None:
        return None
    match = shops.of(session)
    thread = OutreachThread.objects.filter(pk=match.thread or 0).first()
    return _with_videos([session], thread)[0], match


def ready_changed(session: Session) -> None:
    """Staff put Ready to send on the chat or took it off: it counts afresh, and To send is
    brought up to date at once."""
    from . import tasks

    ShopChat.objects.filter(session=session).update(left_out="")
    transaction.on_commit(tasks.keep_drafts.delay)


def picked_for(threads: QuerySet[OutreachThread], since: datetime) -> Session | None:
    """The newest chat made `since` then that staff picked one of these threads for by hand,
    as Start its ad does."""
    picked = made_by_staff().filter(shop_chat__thread__in=threads, created_at__gte=since)
    return picked.order_by("-created_at").first()


def on_shared_site(page: str) -> bool:
    """Whether many shops sell on this page's site, so only the page itself is the shop's."""
    return is_shared_site(_site(page))


def pick_shop(session: Session, thread: OutreachThread) -> None:
    """Staff say which shop this chat is for."""
    ShopChat.objects.update_or_create(session=session, defaults={"thread": thread, "left_out": ""})


def leave_out(sessions: list[Session], why: ShopChat.LeftOut) -> None:
    for session in sessions:
        ShopChat.objects.update_or_create(session=session, defaults={"left_out": why})


def take_back(sessions: Iterable[UUID]) -> None:
    """Undo a Skip: these chats count again. One left out because another was picked stays out."""
    ShopChat.objects.filter(session__in=list(sessions), left_out=LeftOut.SKIPPED).update(
        left_out=""
    )
