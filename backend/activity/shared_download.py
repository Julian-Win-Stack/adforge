"""Who may download a video from its shared link's page (spec #2083, ticket #2085). A link is
watch only, except one to an ad staff sent to one shop: its Download is open once that shop has
a card, and asks for the card until then. With the founding offer off every link has Download."""

import logging
from typing import Any

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser, User
from django.db.models import QuerySet

from accounts import ad_limit, founding_offer, pay_link, payments
from chat.models import SharedVideo
from jobs import preview_copy
from outreach.models import OutreachThread

from . import shared_question

logger = logging.getLogger(__name__)

WATCH_ONLY: dict[str, Any] = {"state": "none"}
OPEN: dict[str, Any] = {"state": "open"}


def state(link: SharedVideo, viewer: AbstractBaseUser | AnonymousUser) -> dict[str, Any]:
    """What the watch page needs to draw Download. `state`: "none" (watch only), which comes with
    `app_link`, the app's address, for a shop that can download its ad there; "open"; or "ask",
    which comes with `box`, the offer box for the shop, and `shop_link`, the shop's own link when
    this viewer may have it. `viewer` is who the browser is signed in as, if anyone."""
    if not founding_offer.is_on():
        return OPEN
    thread = _sent_to(link)
    if thread is None:
        if not _shop_gets_in(link, viewer):
            return WATCH_ONLY
        return WATCH_ONLY | {"app_link": f"{settings.PUBLIC_APP_URL.rstrip('/')}/"}
    box = _box(thread, viewer)
    if box is None:
        return OPEN
    # An open doesn't count as sending the shop its link: it counts once it is opened.
    address, _ = shared_question.shop_link(link, viewer, sent=False)
    return {"state": "ask", "box": box, "shop_link": address}


def plays_preview(link: SharedVideo, viewer: AbstractBaseUser | AnonymousUser) -> bool:
    """Whether the link plays the ad's preview copy: the preview mark is on, and the link's shop
    has no card. A shop with one shares its own ad clean, though the page is watch only."""
    if not founding_offer.preview_mark_on() or not preview_copy.is_clean_ad(link.attachment.file):
        return False
    if state(link, viewer)["state"] == "open":
        return False
    owner = link.attachment.message.session.owner
    return owner is None or owner.is_staff or founding_offer.sees_preview(owner)


def back_from_card_page(token: str) -> dict[str, Any]:
    """Keeps what the Stripe page opened with this token saved or paid. `card`: "saved", with
    `line` to show; "not_finished" when it was left; "unknown" when Stripe couldn't be asked."""
    try:
        line = pay_link.keep(token)
    except payments.StripeFailed:
        logger.exception("Couldn't read the Stripe page a shared link opened")
        return {"card": "unknown"}
    return {"card": "not_finished"} if line is None else {"card": "saved", "line": line}


def open_card_page(
    link: SharedVideo, viewer: AbstractBaseUser | AnonymousUser, page: str, browser: str = ""
) -> str | None:
    """Opens the Stripe page the link's box offers and answers its address, or None when the
    link asks for no card. It comes back to `page`, the link's own watch page.
    `browser` is the viewer id it was pressed in."""
    thread = _sent_to(link) if founding_offer.is_on() else None
    if thread is None or _box(thread, viewer) is None:
        return None
    account = _payer(thread, viewer)
    # A forwarded link never shows the shop's other email.
    shown_as = thread.shop_email if account is not None and account != viewer else ""
    opened = pay_link.open_from(thread.shop_email, page, account, shown_as=shown_as, viewer=browser)
    return opened.url if opened else None


def _shop_gets_in(link: SharedVideo, viewer: AbstractBaseUser | AnonymousUser) -> bool:
    """Whether the ad is in a shop's account, and the shop can open the app from this browser. One
    that came in by its own link has no password, so signed out it would only meet a sign-in."""
    owner = link.attachment.message.session.owner
    if owner is None or owner.is_staff:
        return False
    return owner == viewer or owner.has_usable_password()


def _sent_to(link: SharedVideo) -> OutreachThread | None:
    """The one shop staff sent this ad to, or None: a link the shop made itself, or one that
    fits no single shop."""
    from outreach import chats  # The outreach app reads this one.

    return chats.thread_of_link(link) if shared_question.asks(link) else None


def _box(thread: OutreachThread, viewer: AbstractBaseUser | AnonymousUser) -> dict[str, Any] | None:
    """The box the shop is offered, or None when it has a card: on its email, or on the
    account its own link made, which may have another email (ADR 0055)."""
    _, box = pay_link.box_for(thread.shop_email)
    if box is None:
        return None
    if any(founding_offer.offer_for(made) is None for made in _made_by_its_links(thread)):
        return None
    account = _payer(thread, viewer)
    return box if account is None else founding_offer.offer_for(account)


def _payer(thread: OutreachThread, viewer: AbstractBaseUser | AnonymousUser) -> User | None:
    """The account whose card it is: the shop's own one signed in here, else the one its own
    link made, so the shop is never asked for a second card. None: the shop's email pays."""
    return _shops_account(thread, viewer) or _made_by_its_links(thread).order_by("pk").first()


def _made_by_its_links(thread: OutreachThread) -> QuerySet[User]:
    return User.objects.filter(shop_link__thread__shop_email__iexact=thread.shop_email)


def _shops_account(thread: OutreachThread, viewer: AbstractBaseUser | AnonymousUser) -> User | None:
    """The account this browser is signed in to, when it is the shop's own."""
    if not isinstance(viewer, User) or not ad_limit.limited(viewer):
        return None
    if viewer.username == thread.shop_email.strip().lower():
        return viewer
    return viewer if viewer in _made_by_its_links(thread) else None
