"""Opening a chat of its own for another product, so a shop never has to start one. The app
does it by itself for a link the owner sent (`open_waiting`, once the Producer's turn is over),
after a safety-filter stop without a Producer turn (`open_after_a_filter_stop`), and at a press
of the button under a product it found by name or under a full chat's last line (`open_chat`).

The new chat starts with the owner's own message. The old one says one line, and when nothing
was made in it, it stops: it takes no more paid calls and doesn't count as a working chat."""

import logging
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework import status

from accounts import ad_limit
from chat import messages, waiting_messages
from chat.models import Message, OtherProduct, Session
from gateway.models import ModelCall
from jobs import notices
from jobs.models import Job, Product, Scene

from . import cut, loop, other_products
from .models import SystemNote
from .owner_links import every_link, with_only

logger = logging.getLogger(__name__)

State = OtherProduct.State

IN_A_NEW_CHAT = "Your {name} ad is in a new chat. I moved you there."
HAS_A_CHAT = "Your {name} ad already has a chat. I moved you there."
READY_TO_START = "Your {name} ad gets a chat of its own. Press the button when you want it."


class NotOpened(Exception):
    """The chat can't open now; the message says why, for the shop owner."""

    def __init__(self, detail: str, body: dict[str, object] | None = None) -> None:
        self.body = body or {"detail": detail}
        super().__init__(detail)


class OwnerWroteOrPaused(Exception):
    """The owner wrote or paused as the chat was about to open by itself."""


def open_waiting(session: Session) -> bool:
    """Open a chat for each product the owner's links asked for, once the Producer has read
    their words, and say whether one opened. Nothing opens while the owner has written more,
    which may say otherwise, or has paused. At most as many open by themselves as may work at
    once; the rest get a button, as does one that can't start now."""
    waiting = list(session.other_products.filter(state=State.OPENS))
    if not waiting or _unread(session) or loop.paused(session):
        return False
    opened = 0
    for row in waiting:
        if opened < ad_limit.CHATS_AT_ONCE:
            try:
                open_chat(session, row.pk, just_stopped=opened > 0)
            except OwnerWroteOrPaused:
                break  # The Producer reads their words first; the rows still wait.
            except NotOpened as refused:
                _offer(session, row, str(refused))
            else:
                opened += 1
        else:
            _offer(session, row, READY_TO_START.format(name=_name(row)))
    return opened > 0


def open_after_a_filter_stop(session: Session) -> int | None:
    """Open the new chat straight away for a link sent after a safety filter stopped this chat's
    ad, since another Producer turn here would be stopped again. Gives the last message read, or
    None when the chat isn't stopped so or no message brings another product's link."""
    stopped = _filter_stopped_at(session)
    if stopped is None:
        return None
    answered = ModelCall.objects.filter(
        session=session,
        purpose="produce",
        outcome=ModelCall.Outcome.SUCCEEDED,
        created_at__gt=stopped,
    )
    if answered.exists():
        return None
    session.refresh_from_db(fields=["producer_read_up_to", "paused_at"])
    said = [
        message
        for message in session.messages.filter(
            role=Message.Role.USER, pasted_page=False, seq__gt=session.producer_read_up_to
        ).order_by("seq")
        if every_link(message.text)
    ]
    if session.paused_at is not None or not said:
        return None
    if not other_products.wanted_after_a_stop(session, said):
        return None
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        waiting_messages.mark_taken(locked, said)
        read = said[-1].seq
        loop._give(locked, read, timezone.now())
        locked.producer_read_up_to = max(read, locked.producer_read_up_to)
        locked.save(update_fields=["producer_read_up_to"])
    open_waiting(session)
    return read


def full_chat_product(session: Session) -> OtherProduct | None:
    """This chat's own product, for the button under a full chat's last line. None when the
    chat has no link to start a new one from."""
    product = Product.objects.filter(session=session).first()
    if product is None or not product.product_url:
        return None
    row, _ = OtherProduct.objects.get_or_create(
        session=session,
        link=product.product_url,
        defaults={
            "name": product.product_name[:300],
            "state": State.OFFERED,
            "full_chat": True,
        },
    )
    return row


def open_chat(
    session: Session, other_id: int, *, pressed_by: User | None = None, just_stopped: bool = False
) -> UUID:
    """Open the chat of this session's other product, or find the one it has, and give its id.
    Pressed twice, or on two devices, it is one chat. Raises NotOpened, with nothing changed,
    when it can't start now, and OwnerWroteOrPaused when it isn't pressed and the owner did
    either; `just_stopped`: the pause is the one opening another chat left."""
    from chat import api

    from .tasks import hold_one_at_a_time_lock

    with transaction.atomic():
        # The same order as a message sent takes them in: the shared lock, then the chat's.
        hold_one_at_a_time_lock()
        locked = Session.objects.select_for_update().get(pk=session.pk)
        # A message being sent holds these locks, so one may have come while this waited.
        unread = _unread(locked)
        if pressed_by is None and (unread or (loop.paused(locked) and not just_stopped)):
            raise OwnerWroteOrPaused
        row = OtherProduct.objects.select_for_update().get(pk=other_id, session=locked)
        chat = None
        if row.opened_chat is not None:
            chat = Session.objects.filter(pk=row.opened_chat, deleted_at=None).first()
        app_opened = row.app_opened if chat is not None else False
        if chat is None and not row.full_chat:
            chat = _chat_it_has(locked, row)
        said = None
        if row.message_seq is not None:
            said = locked.messages.filter(seq=row.message_seq).first()
        found = chat is not None
        if not unread and not _anything_made(locked):
            _stop(locked)
        # A chat this app stopped when the owner left it takes their words to go on.
        stopped = (
            chat is not None
            and row.state != State.OPENED
            and chat.paused_at is not None
            and not _anything_made(chat)
        )
        if chat is None or stopped:
            actor = pressed_by or (said.sent_by if said is not None else None) or locked.owner
            if actor is None:
                raise NotOpened("This chat has no owner to open a new chat for.")
            chat = chat or Session.objects.create(owner=locked.owner)
            try:
                ad_limit.refuse_if_paused(chat, actor)
            except ad_limit.AccountPaused as paused:
                raise NotOpened(str(paused), paused.response_body()) from paused
            sent = api._send(
                chat, api.SendSerializer(data={"text": _first_words(row, said)}), actor
            )
            if sent.status_code != status.HTTP_201_CREATED:
                raise NotOpened(str(sent.data.get("detail", "")), dict(sent.data))
            if said is not None:
                _carry_files(said, chat)
            app_opened = not found
        row.state = State.OPENED
        row.opened_chat = chat.pk
        row.app_opened = app_opened
        row.opened_at = row.opened_at or timezone.now()
        row.save()
        _shown_again(locked, row)
        name = _name(row)
        if pressed_by is None:
            messages.add(
                locked,
                role=Message.Role.NOTICE,
                level=Message.Level.INFO,
                text=(HAS_A_CHAT if found else IN_A_NEW_CHAT).format(name=name),
                other_product=row.pk,
            )
        SystemNote.objects.create(
            session=locked,
            kind=SystemNote.Kind.OWN_CHAT,
            text=f"The app opened a chat of its own for {name} ({row.link}) and moved the shop "
            "owner there. Its ad is made there, so do nothing for it here.",
        )
    return chat.pk


def handed_over_since(session: Session, since: datetime) -> bool:
    """Whether, since the owner last wrote, the app opened or offered a chat for another product
    or asked for its link, in a chat with nothing made: there is nothing to carry on with."""
    return session.other_products.filter(
        state__in=[State.OPENED, State.OFFERED, State.NEEDS_LINK], updated_at__gt=since
    ).exists() and not _anything_made(session)


def _unread(session: Session) -> bool:
    """Whether the owner wrote something the Producer hasn't read."""
    return session.messages.filter(
        role=Message.Role.USER, pasted_page=False, seq__gt=F("session__producer_read_up_to")
    ).exists()


def _name(row: OtherProduct) -> str:
    return row.name or other_products.NAMELESS


def _filter_stopped_at(session: Session) -> datetime | None:
    return max(
        (
            datetime.fromisoformat(warning["at"])
            for warning in notices.warnings_for(session)
            if warning.get("kind") == notices.AD_BLOCKED_BY_FILTER.name
        ),
        default=None,
    )


def _anything_made(session: Session) -> bool:
    """Whether an ad was started here: ideas alone are nothing made."""
    return (
        Scene.objects.filter(job__session=session).exists()
        or Job.objects.filter(session=session, chosen_plan__has_key="idea").exists()
    )


def _stop(locked: Session) -> None:
    """Stop a chat with nothing made in it, as a pause would, without a line of its own. The
    owner's next message or pick here starts it again (pause.clear)."""
    from .tasks import LET_GO

    if locked.paused_at is not None:
        return
    locked.paused_at = timezone.now()
    locked.producer_running = False
    for name, value in LET_GO.items():
        setattr(locked, name, value)
    locked.save(update_fields=["paused_at", "producer_running", *LET_GO])
    cut.raise_stamp(locked)


def _first_words(row: OtherProduct, said: Message | None) -> str:
    from chat import api

    words = with_only(said.text, row.link) if said is not None else row.link
    return words if len(words) <= api.MAX_TEXT_CHARACTERS else row.link


def _carry_files(said: Message, chat: Session) -> None:
    """The photos and videos sent with the message go with it."""
    sent = chat.messages.filter(role=Message.Role.USER).order_by("seq").last()
    if sent is None:
        return
    for file in said.attachments.order_by("position"):
        sent.attachments.create(position=file.position, kind=file.kind, file=file.file)


def _chat_it_has(locked: Session, row: OtherProduct) -> Session | None:
    """The newest chat of this owner already about the product, other than this one. A full
    chat can't take it on."""
    chats = Session.objects.filter(owner=locked.owner, deleted_at=None).exclude(pk=locked.pk)
    if locked.owner is None:
        return None
    links = [row.link]
    about = Product.objects.filter(session__in=chats).order_by("-session__created_at")
    ids = [
        product.session_id
        for product in about.only("session", "product_url", "page_final_url", "page_canonical_url")
        if _same(links, [product.product_url, product.page_final_url, product.page_canonical_url])
    ]
    # One opened a moment ago has no product until its page read starts.
    ids += [
        opened
        for link, opened in OtherProduct.objects.filter(
            session__owner=locked.owner, opened_chat__in=chats.values("pk"), full_chat=False
        ).values_list("link", "opened_chat")
        if _same(links, [link])
    ]
    for chat in chats.filter(pk__in=[each for each in ids if each]).order_by("-created_at"):
        if not any(
            warning.get("kind") == notices.CHAT_FULL.name for warning in notices.warnings_for(chat)
        ):
            return chat
    return None


def _same(links: Sequence[str], known: Sequence[str]) -> bool:
    return any(other_products.same_one(link, known) for link in links)


def _offer(session: Session, row: OtherProduct, text: str) -> None:
    """Show the product with the button that opens its chat, saying why it didn't by itself."""
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=session.pk)
        row.state = State.OFFERED
        row.save(update_fields=["state", "updated_at"])
        messages.add(
            locked,
            role=Message.Role.NOTICE,
            level=Message.Level.INFO,
            text=text,
            other_product=row.pk,
        )


def _shown_again(locked: Session, row: OtherProduct) -> None:
    """Pages open on the chat read its messages about this product again."""
    locked.messages.filter(other_product=row).update(change=messages.next_change(locked))
