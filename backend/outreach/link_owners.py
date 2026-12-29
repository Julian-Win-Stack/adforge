"""Which shop a link in an email belongs to, when that is not the shop the email is for (ADR 0067).
Exact codes only: a link that matches nothing we made, or whose shop isn't one for sure, is
nobody's."""

import re

from chat.models import SharedVideo

from . import chats, shop_links
from .models import OutreachMessage, OutreachThread, ShopLink

_START = re.compile(r"/start/([\w-]+)")


def start_tokens(text: str) -> set[str]:
    return set(_START.findall(text))


def of_others(emails: list[tuple[OutreachThread, str]]) -> list[list[ShopLink]]:
    """For each email to a thread's shop, the start links in it that are another shop's."""
    tokens = [start_tokens(text) for _, text in emails]
    wanted = set().union(*tokens)
    known = (
        ShopLink.objects.select_related("thread")
        .filter(token__in=wanted)
        .in_bulk(field_name="token")
        if wanted
        else {}
    )
    return [
        [
            known[token]
            for token in sorted(found)
            if token in known and not _is_its(known[token], thread)
        ]
        for (thread, _), found in zip(emails, tokens, strict=True)
    ]


def _is_its(link: ShopLink, thread: OutreachThread) -> bool:
    return link.thread_id == thread.pk or thread.shop_email.lower() in shop_links.emails_of(link)


def shop_of(link: ShopLink) -> str:
    return str(link.thread or link)


def whose(shop: str) -> str:
    return f"{shop}'" if shop.lower().endswith("s") else f"{shop}'s"


def problems(emails: list[tuple[OutreachThread, str]]) -> list[str]:
    """For each email that waits to go to a thread's shop, why its links keep it here, or ""."""
    return [
        f"This email has {whose(shop_of(links[0]))} link in it, not {whose(str(thread))}. "
        "Press Edit to change it."
        if links
        else ""
        for (thread, _), links in zip(emails, of_others(emails), strict=True)
    ]


def other_shop_of(
    video: SharedVideo, message: OutreachMessage, shops: chats.Shops
) -> OutreachThread | None:
    """The one other shop this video is for, by what was known before the email `message` that
    carries it: its chat's shop, else the one it was emailed to earlier. None when it is this
    shop's, when this shop got it before, and when no one shop is sure."""
    earlier = {
        thread_id
        for thread_id, text in OutreachMessage.objects.filter(
            sender=OutreachMessage.Sender.JULIAN,
            text__contains=f"/watch/{video.token}",
            at__lt=message.at,
        ).values_list("thread_id", "text")
        if video.token in chats.watch_tokens(text)
    }
    of_chat = set(shops.of(video.attachment.message.session).threads)
    threads = OutreachThread.objects.in_bulk(of_chat | earlier)
    this_shop = message.thread.shop_email.lower()
    if any(
        pk == message.thread_id or one.shop_email.lower() == this_shop
        for pk, one in threads.items()
    ):
        return None
    fits = [threads[pk] for pk in sorted(of_chat or earlier) if pk in threads]
    return fits[0] if len({one.shop_email.lower() for one in fits}) == 1 else None
