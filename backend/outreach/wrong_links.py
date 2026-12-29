"""Another shop's link in an email Julian sent (ADR 0067): finding it, telling him, and what his
buttons on its line do. Nothing here locks a link or sends an email to a shop by itself.

A sweep of its own looks through the emails after they are kept, so that a fault here never
keeps an email out."""

import logging
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Min, Q, QuerySet
from django.utils import timezone

from activity import staff_mail
from activity.models import Mailed
from activity.stuck_alerts import cut
from adforge import monitoring
from chat.models import SharedVideo

from . import chats, draft_writing, drafts, link_owners
from .link_owners import whose
from .models import OutreachMessage, OutreachSettings, ShopLink, WrongLink
from .newest_words import newest_words

logger = logging.getLogger(__name__)

NOT_LOCKABLE = "A video's link signs nobody in, so there is nothing to lock."


def catch() -> None:
    """Look through Julian's emails that came in since the last time."""
    waiting = OutreachMessage.objects.filter(
        sender=OutreachMessage.Sender.JULIAN,
        links_checked_at=None,
        at__gte=OutreachSettings.current().links_checked_from,
    ).select_related("thread")
    shops: chats.Shops | None = None
    for message in waiting.order_by("at", "pk"):
        try:
            if shops is None and chats.watch_tokens(message.text):
                shops = chats.Shops()
            for wrong in _look(message, shops):
                _tell(wrong)
        except Exception as error:  # One email's trouble never holds up the others.
            logger.exception("Email %s couldn't be looked through for links", message.pk)
            monitoring.failed("links_not_checked", type(error).__name__, message=message.pk)


def _look(message: OutreachMessage, shops: chats.Shops | None) -> list[WrongLink]:
    """The wrong links of this email, kept."""
    thread, text = message.thread, message.text
    fresh = _fresh_tokens(message)
    [links] = link_owners.of_others([(thread, text)])
    wrong: list[dict[str, Any]] = [
        {"shop_link": link, "defaults": {"shop": link_owners.shop_of(link)[:254]}}
        for link in links
        if link.token in fresh
    ]
    if shops is not None:
        videos = SharedVideo.objects.filter(
            token__in=fresh.intersection(chats.watch_tokens(text))
        ).select_related(
            "attachment__message__session__shop_chat",
            "attachment__message__session__staff_note",
            "attachment__message__session__product",
        )
        for video in videos.order_by("pk"):
            if owner := link_owners.other_shop_of(video, message, shops):
                wrong.append({"shared_video": video, "defaults": {"shop": str(owner)[:254]}})
    with transaction.atomic():
        found = [WrongLink.objects.get_or_create(message=message, **one)[0] for one in wrong]
        # Not when the rest of its words came in this moment: it is looked through again.
        OutreachMessage.objects.filter(pk=message.pk, text=text).update(
            links_checked_at=timezone.now()
        )
    return found


def _fresh_tokens(message: OutreachMessage) -> set[str]:
    """The codes of the links this email brings, not ones it only has quoted from an email
    before it in the thread."""

    def tokens(text: str) -> set[str]:
        return link_owners.start_tokens(text) | set(chats.watch_tokens(text))

    fresh, every = tokens(newest_words(message.text)), tokens(message.text)
    if every - fresh:
        earlier = message.thread.messages.filter(at__lt=message.at).values_list("text", flat=True)
        fresh |= every.difference(*(tokens(text) for text in earlier))
    return fresh


def words(wrong: WrongLink) -> str:
    what = f"{whose(wrong.shop)} link"
    if wrong.shared_video_id:
        what = f"the link to {whose(wrong.shop)} video"
    return f"Your email to {wrong.message.thread} carries {what}."


def _tell(wrong: WrongLink) -> None:
    """Email staff of it, once."""
    if not settings.ACTIVITY_ALERTS:
        return
    said = words(wrong)
    choice = "send the right link" if wrong.shared_video_id else "lock the link, or send the right"
    lines = [
        said,
        f"Nothing was locked or sent. To {choice}: {_to_send()}",
    ]
    if wrong.message.thread.open_url:
        lines.append(f"Open thread: {wrong.message.thread.open_url}")
    staff_mail.mail_once(
        None, "wrong_link", str(wrong.pk), subject=cut(f"Wrong link: {said}", 200), lines=lines
    )


def _to_send() -> str:
    return f"{settings.PUBLIC_APP_URL.rstrip('/')}/to-send"


def shown() -> QuerySet[WrongLink]:
    """The lines at the top of To send, the newest first."""
    return (
        WrongLink.objects.filter(dismissed_at=None)
        .select_related("message__thread", "shop_link")
        .order_by("-found_at", "-pk")
    )


def undecided() -> int:
    """How many of them wait for Julian: a locked link's line only holds its Unlock."""
    return shown().filter(Q(shop_link=None) | Q(shop_link__locked_at=None)).count()


# --- His buttons ---


def lock(wrong: WrongLink) -> None:
    with transaction.atomic():
        link = _link(wrong)
        if link.locked_at is None:
            link.locked_at = timezone.now()
            link.lock_from = link.wrong_links.aggregate(at=Min("message__at"))["at"]
            link.save(update_fields=["locked_at", "lock_from"])


def unlock(wrong: WrongLink) -> None:
    with transaction.atomic():
        link = _link(wrong)
        link.locked_at = link.lock_from = None
        link.save(update_fields=["locked_at", "lock_from"])


def _link(wrong: WrongLink) -> ShopLink:
    if wrong.shop_link_id is None:
        raise drafts.Refused(NOT_LOCKABLE)
    return ShopLink.objects.select_for_update().get(pk=wrong.shop_link_id)


def dismiss(wrong: WrongLink) -> None:
    """Take its line off To send. A lock stays."""
    WrongLink.objects.filter(pk=wrong.pk, dismissed_at=None).update(dismissed_at=timezone.now())


def write_the_right_one(wrong: WrongLink, by: User) -> None:
    """An email with the shop's own link waits on To send. Raises drafts.Refused."""
    drafts.ask_for(wrong.message.thread_id, draft_writing.RIGHT_LINK_NOTE, by)


# --- Someone else at a locked link ---

# A stranger can type any number of them, and the app's confirm emails share the day's limit.
_REFUSALS_MAILED_A_DAY = 5
_REFUSED = "locked_link"


def refused_at_lock(link: ShopLink, typed: str) -> None:
    """Someone typed an email that isn't the link's: staff hear which, and the link's line is
    back on To send with its Unlock, in case it was the shop."""
    newest = link.wrong_links.order_by("-found_at", "-pk").first()
    if newest is not None:
        WrongLink.objects.filter(pk=newest.pk).update(dismissed_at=None)
    lately = timezone.now() - timedelta(days=1)
    mailed = Mailed.objects.filter(kind=_REFUSED, key__startswith=f"{link.pk} ", at__gt=lately)
    if not settings.ACTIVITY_ALERTS or mailed.count() >= _REFUSALS_MAILED_A_DAY:
        return
    shop, typed = link_owners.shop_of(link), cut(typed, 254)
    staff_mail.mail_once(
        None,
        _REFUSED,
        f"{link.pk} {typed.lower()}"[:80],
        subject=cut(f"Someone else tried {whose(shop)} link: {typed}", 200),
        lines=[
            f"Someone typed {typed} on {whose(shop)} locked link, and it didn't open.",
            f"If that is the shop, press Unlock on To send: {_to_send()}",
        ],
    )
