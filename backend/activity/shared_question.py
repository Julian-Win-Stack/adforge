"""The question under a shared video (ticket #2015): "Julian here. I made this for you. Is it
good enough to post?". It is asked of whoever opens a link made from a staff account's session,
staff included, though nothing staff answer is kept. Each viewer's answer is kept against the
link, with what they type under it, or only their own words with no pick (ticket #2072); they
may change it later. Staff hear of it by email
(activity/answer_mail.py)."""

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
    SharedAnswer.Answer.OWN_WORDS,
)


def shop_link(
    link: SharedVideo, viewer: AbstractBaseUser | AnonymousUser, *, sent: bool = True
) -> tuple[str | None, bool]:
    """The shop's own link, which the page's two buttons open, made now if there is none; and
    whether there is one this viewer isn't given. A started link signs in anyone who opens it,
    and videos get forwarded, so then only the shop's own account gets its address. With `sent`
    off (staff looking) a link made now doesn't count as sent to the shop."""
    from outreach import chats, shop_links, tasks  # The outreach app reads this one.
    from outreach.models import ShopLink

    thread = chats.thread_of_link(link)
    if thread is None:
        return None, False
    had = ShopLink.objects.filter(thread=thread).exists()
    own = shop_links.for_thread(thread, sent=sent)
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
    return _page(
        kept.answer if kept else None,
        text_sent=kept is not None and kept.text_sent_at is not None,
        text=kept.text if kept else "",
        shop_link=address,
        link_in_email=in_email,
        seen_before=kept is not None
        or bool(viewer)
        and Row.objects.filter(
            shared_video=link, viewer=viewer, kind=Row.Kind.SHARED_PLAY
        ).exists(),
    )


def staff_state(
    link: SharedVideo,
    account: AbstractBaseUser | AnonymousUser,
    answer: str | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    """The same for a staff look (activity/staff_looks.py): what a shop would see after this
    `answer` and `text`. None of it is kept, so an opening page always asks afresh."""
    address, in_email = (
        shop_link(link, account, sent=False) if answer in _LEAD_ON else (None, False)
    )
    return _page(
        answer,
        text_sent=bool(_clean(text)),
        text=_clean(text),
        shop_link=address,
        link_in_email=in_email,
        seen_before=answer is not None,
    )


def _page(
    answer: str | None,
    *,
    text_sent: bool,
    text: str,
    shop_link: str | None,
    link_in_email: bool,
    seen_before: bool,
) -> dict[str, Any]:
    return {
        "answer": answer,
        "text_sent": text_sent,
        # Words sent with no pick, which the page shows back and lets them edit.
        "own_words": text if answer == SharedAnswer.Answer.OWN_WORDS else "",
        "shop_link": shop_link,
        "link_in_email": link_in_email,
        "seen_before": seen_before,
    }


def _clean(text: str | None) -> str:
    """The words as kept: the database takes neither a NUL nor half an emoji."""
    words = (text or "").replace("\x00", "").encode(errors="ignore").decode()
    return words.strip()[:TEXT_LIMIT]


def says_nothing(answer: str, text: str | None) -> bool:
    """Whether this is an answer in the viewer's own words with no words in it."""
    return answer == SharedAnswer.Answer.OWN_WORDS and not _clean(text)


def save(
    link: SharedVideo, viewer: str, answer: SharedAnswer.Answer, text: str | None = None
) -> tuple[SharedAnswer, bool]:
    """Keeps the viewer's tap, and with `text` what they sent under it. A different answer
    replaces the earlier one and its text, and takes text again; under one answer the first
    text stands, but different words of their own are a new answer. Gives
    the answer kept and whether anything new was."""
    words = _clean(text)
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
        if answer == SharedAnswer.Answer.OWN_WORDS and words != kept.text:
            kept.answered_at = timezone.now()
            kept.text_sent_at = None
        if words and kept.text_sent_at is None:
            kept.text = words
            kept.text_sent_at = timezone.now()
            new = True
        if new:
            kept.save()
    return kept, new
