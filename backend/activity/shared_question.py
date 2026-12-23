"""The question under a shared video (ticket #2015): "Julian here. I made this for you. Is it
good enough to post?". It is asked of whoever opens a link made from a staff account's session,
never of staff themselves. Each viewer's answer is kept against the link, with what they type
under it; they may change it later. Staff hear of it by email (activity/answer_mail.py)."""

from typing import Any

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.db import transaction
from django.utils import timezone

from chat.models import SharedVideo

from .models import Row, SharedAnswer

TEXT_LIMIT = 2000


def asks(link: SharedVideo) -> bool:
    """Whether the link's page asks: its session is a staff account's. A session from before
    accounts has no owner, so there the link's maker says."""
    owner = link.attachment.message.session.owner or link.made_by
    return owner is not None and owner.is_staff


# The answers whose next step is the shop's own link.
_LEAD_ON = (
    SharedAnswer.Answer.YES,
    SharedAnswer.Answer.PRODUCT_WRONG,
    SharedAnswer.Answer.NOT_MY_STYLE,
)


def shop_link(
    link: SharedVideo, viewer: AbstractBaseUser | AnonymousUser
) -> tuple[str | None, bool]:
    """The shop's own link, which the page's two buttons open, made now if there is none; and
    whether there is one this viewer isn't given. A started link signs in anyone who opens it,
    and videos get forwarded, so then only the shop's own account gets its address."""
    from outreach import chats, shop_links, tasks  # The outreach app reads this one.
    from outreach.models import ShopLink

    thread = chats.thread_of_link(link)
    if thread is None:
        return None, False
    had = ShopLink.objects.filter(thread=thread).exists()
    own = shop_links.for_thread(thread)
    if not had:
        transaction.on_commit(lambda: tasks.find_shop_link_product.delay(own.pk), robust=True)
    if own.switched_off_at is not None:
        return None, False
    if own.account is not None and own.account != viewer:
        return None, True
    return shop_links.address(settings.PUBLIC_APP_URL, own), False


def state(
    link: SharedVideo, viewer: str, account: AbstractBaseUser | AnonymousUser
) -> dict[str, Any]:
    """What the watch page needs to ask this viewer, or to show what they answered. `account`
    is who the browser is signed in as, if anyone.
    `seen_before`: they played the video or answered already, so an opening page asks at once."""
    kept = SharedAnswer.objects.filter(shared_video=link, viewer=viewer).first() if viewer else None
    address, in_email = (
        shop_link(link, account) if kept and kept.answer in _LEAD_ON else (None, False)
    )
    return {
        "answer": kept.answer if kept else None,
        "text_sent": kept is not None and kept.text_sent_at is not None,
        "shop_link": address,
        "link_in_email": in_email,
        "seen_before": kept is not None
        or bool(viewer)
        and Row.objects.filter(
            shared_video=link, viewer=viewer, kind=Row.Kind.SHARED_PLAY
        ).exists(),
    }


def save(
    link: SharedVideo, viewer: str, answer: SharedAnswer.Answer, text: str | None = None
) -> tuple[SharedAnswer, bool]:
    """Keeps the viewer's tap, and with `text` what they sent under it. A different answer
    replaces the earlier one and its text, and takes text again; under one answer the first
    text stands. Gives the answer kept and whether anything new was."""
    # The database takes neither a NUL nor half an emoji.
    words = (text or "").replace("\x00", "").encode(errors="ignore").decode()
    words = words.strip()[:TEXT_LIMIT]
    with transaction.atomic():
        _, new = SharedAnswer.objects.get_or_create(
            shared_video=link, viewer=viewer, defaults={"answer": answer}
        )
        kept = SharedAnswer.objects.select_for_update().get(shared_video=link, viewer=viewer)
        if kept.answer != answer:
            kept.answer = answer
            kept.answered_at = timezone.now()
            # Words said about the earlier answer are not about this one.
            kept.text = kept.mailed_text = ""
            kept.text_sent_at = None
            new = True
        if words and kept.text_sent_at is None:
            kept.text = words
            kept.text_sent_at = timezone.now()
            new = True
        if new:
            kept.save()
    return kept, new
