"""The founding offer (spec #1544): its settings, the words a shop sees, and the Terms.

Staff change every number and word on the Offer page and a save is live at once. Texts keep
their placeholders ({ads}, {price}, ...) and are filled here, on the server, when they are
shown, so a new price changes every sentence without touching the texts.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import models, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from . import ad_limit, payments
from .models import Card, CardPage, OfferSettings, TermsVersion

if TYPE_CHECKING:
    from chat.models import Session

logger = logging.getLogger(__name__)

STARTING_TERMS = Path(__file__).parent / "starting_terms.md"

NUMBERS = {"ads_a_month": "Ads a month", "price": "Price", "spots": "Spots"}

# Every text field, its name on the Offer page, and the placeholders it may use beyond the
# numbers every text may use.
_EVERY_TEXT = {"ads", "price", "spots", "free_ads"}
TEXTS: dict[str, tuple[str, set[str]]] = {
    "before_lines": ("Lines before launch", set()),
    "before_note": ("Quiet line before launch", set()),
    "before_button": ("Button before launch", set()),
    "before_button_note": ("Words beside the button before launch", set()),
    "before_small_print": ("Small print before launch", {"terms"}),
    "after_lines": ("Lines after launch", set()),
    "after_note": ("Quiet line after launch", set()),
    "after_button": ("Button after launch", set()),
    "after_button_note": ("Words beside the button after launch", set()),
    "after_small_print": ("Small print after launch", {"terms"}),
    "saved_line": ("Line once the card is saved", set()),
    "failed_line": ("Line after a failed charge", set()),
    "failed_button": ("Button after a failed charge", set()),
    "receipt_subject": ("Receipt email subject", set()),
    "receipt_body": ("Receipt email", {"month_end"}),
    "failed_subject": ("Failed charge email subject", set()),
    "failed_body": ("Failed charge email", {"link"}),
    "terms": ("Terms", set()),
}

# Texts a box may go without: it then draws nothing in their place.
OPTIONAL = {"before_note", "before_button_note", "after_note", "after_button_note"}

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class Refused(Exception):
    """A save that can't be kept: says which field and why, in a plain sentence."""

    def __init__(self, field: str, sentence: str) -> None:
        super().__init__(sentence)
        self.field = field
        self.sentence = sentence


def current() -> OfferSettings:
    """The offer's settings. A box starts with them (migration 0008); a database emptied
    since gets the starting values back on first read."""
    offer, _ = OfferSettings.objects.get_or_create(pk=1)
    return offer


def current_terms() -> TermsVersion:
    """The Terms shops agree to now: the newest version."""
    newest = TermsVersion.objects.order_by("-number").first()
    if newest is not None:
        return newest
    text = STARTING_TERMS.read_text().rstrip("\n")
    version, _ = TermsVersion.objects.get_or_create(number=1, defaults={"text": text})
    return version


def fill(text: str, offer: OfferSettings, **more: str) -> str:
    """The text with its placeholders filled: the numbers, and any of `more`. A placeholder
    it has no value for, such as {terms} that the page turns into a link, stays as it is."""
    values = {
        "ads": str(offer.ads_a_month),
        "price": f"${offer.price}",
        "spots": str(offer.spots),
        "free_ads": str(ad_limit.NEW_ACCOUNT_FREE_ADS),
        **more,
    }
    return _PLACEHOLDER.sub(lambda found: values.get(found[1], found[0]), text)


def as_json(offer: OfferSettings) -> dict[str, Any]:
    """What the Offer page edits: every number and text, the Terms included."""
    terms = current_terms()
    settings: dict[str, Any] = {name: getattr(offer, name) for name in NUMBERS}
    settings |= {name: getattr(offer, name) for name in TEXTS if name != "terms"}
    settings["terms"] = terms.text
    return {
        "settings": settings,
        "terms_version": terms.number,
        "terms_saved_at": terms.saved_at,
        "launched_at": offer.launched_at,
        "free_ads": ad_limit.NEW_ACCOUNT_FREE_ADS,
    }


# Far above any real offer, and inside the column.
LARGEST_NUMBER = 1_000_000


def _number(field: str, value: Any) -> int:
    if isinstance(value, str) and re.fullmatch(r"\s*[0-9]+\s*", value):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Refused(field, f"{NUMBERS[field]} must be a whole number above 0.")
    if value > LARGEST_NUMBER:
        raise Refused(field, f"{NUMBERS[field]} must be {LARGEST_NUMBER:,} or less.")
    return value


def _text(field: str, value: Any) -> str:
    label, own = TEXTS[field]
    if not isinstance(value, str) or (not value.strip() and field not in OPTIONAL):
        raise Refused(field, f"{label} can't be empty.")
    text: str = value if value.strip() else ""
    allowed = _EVERY_TEXT | own
    for name in _PLACEHOLDER.findall(text):
        if name not in allowed:
            usable = ", ".join(f"{{{one}}}" for one in sorted(allowed))
            raise Refused(
                field, f"{label} has {{{name}}}, which isn't a placeholder here. Use {usable}."
            )
    if "{" in _PLACEHOLDER.sub("", text) or "}" in _PLACEHOLDER.sub("", text):
        raise Refused(
            field, f"{label} has a {{ or }} that isn't part of a placeholder such as {{ads}}."
        )
    column = None if field == "terms" else OfferSettings._meta.get_field(field)
    longest = column.max_length if isinstance(column, models.Field) else None
    if longest is not None and len(text) > longest:
        raise Refused(field, f"{label} is too long: keep it under {longest} characters.")
    # Lines are one per line: a box never draws an empty one.
    if field.endswith("_lines"):
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    return text.replace("\r\n", "\n")


STALE_TERMS = (
    "The Terms were saved somewhere else since you opened this page. Reload it to see them,"
    " then make your change again."
)


def save(changes: dict[str, Any], by: User) -> OfferSettings:
    """Keeps every number and text in `changes` (others stay as they are), or none of them
    when one is refused. A changed Terms text becomes a new version; with `terms_version`
    sent, it is refused when that is no longer the newest, so an old page can't undo a newer
    save."""
    numbers = {name: _number(name, changes[name]) for name in NUMBERS if name in changes}
    texts = {name: _text(name, changes[name]) for name in TEXTS if name in changes}
    terms = texts.pop("terms", None)
    with transaction.atomic():
        offer = current()
        offer = OfferSettings.objects.select_for_update().get(pk=offer.pk)
        newest = current_terms()
        based_on = changes.get("terms_version")
        if terms is not None and based_on is not None and based_on != newest.number:
            raise Refused("terms", STALE_TERMS)
        if any(getattr(offer, name) != value for name, value in numbers.items()):
            offer.numbers_changed_at = timezone.now()
        for name, value in (numbers | texts).items():
            setattr(offer, name, value)
        offer.save()
        if terms is not None and terms != newest.text:
            TermsVersion.objects.create(number=newest.number + 1, text=terms, saved_by=by)
    return offer


def public_terms() -> dict[str, Any]:
    """The Terms as anyone reads them: filled, with when they were last updated."""
    terms, offer = current_terms(), current()
    numbers = offer.numbers_changed_at
    updated = max(terms.saved_at, numbers) if numbers else terms.saved_at
    return {"text": fill(terms.text, offer), "updated_at": updated}


# Cards on file (ticket #1546).

# How long a month of the offer is: months run back to back from the card being saved, and
# a paid month runs this long from the payment.
MONTH = timedelta(days=30)
# How long a Stripe card page stays open: the check on return looks this far back.
_PAGE_LIFETIME = timedelta(hours=24)
TERMS_URL = "/terms"


def is_on() -> bool:
    """Whether the offer is on: a Stripe key is set and the free ad limit is on."""
    return bool(settings.STRIPE_SECRET_KEY) and ad_limit.limit_from() is not None


@dataclass(frozen=True)
class Month:
    """An account's month of the offer, now."""

    kind: str  # "free_until_launch" or "paid"
    starts_at: datetime
    ends_at: datetime
    of: int


def _live_card(user: User) -> Card | None:
    return Card.objects.filter(user=user, removed_at=None).first()


def month(user: User, now: datetime | None = None) -> Month | None:
    """The account's month now, or None when it has none: no card on file, a removed card, a
    failed charge, or a paid month that has ended."""
    now = now or timezone.now()
    card = _live_card(user)
    if card is None:
        return None
    if card.paid_at is not None:
        ends = card.paid_at + MONTH
        return Month("paid", card.paid_at, ends, card.ads_a_month) if now < ends else None
    if card.failed_at is not None or now < card.saved_at:
        return None
    starts = card.saved_at + MONTH * ((now - card.saved_at) // MONTH)
    return Month("free_until_launch", starts, starts + MONTH, card.ads_a_month)


def ads_begun(user: User, now: datetime | None = None) -> int:
    """The ads of every month the account has begun, for the money stop: each 30-day month
    from a card being saved until it was removed, failed or paid, and each paid month."""
    now = now or timezone.now()
    total = 0
    for card in Card.objects.filter(user=user).select_related("page"):
        ends = [at for at in (card.removed_at, card.failed_at, card.paid_at, now) if at]
        end = min(ends)
        # A card first kept by paying on a pay page never had a month before launch.
        paid_on_page = card.page is not None and card.page.takes_payment
        if end >= card.saved_at and not paid_on_page:
            total += card.ads_a_month * ((end - card.saved_at) // MONTH + 1)
        if card.paid_at is not None:
            total += card.ads_a_month
    return total


def _taken() -> Q:
    return Q(removed_at=None) | Q(paid_at__isnull=False)


def spots_taken() -> int:
    """Accounts with a card on file or that have paid, for staff to read; a removed card
    isn't counted. Nothing is gated on it."""
    return Card.objects.filter(_taken()).values("user").distinct().count()


def _box(
    kind: str,
    lines: str,
    button: str,
    small_print: str,
    *,
    note: str = "",
    button_note: str = "",
    **numbers: str,
) -> dict[str, Any]:
    """A box as the shop sees it: the first line its headline and each other line a row,
    "lead | detail", which the page splits; the quiet note under the rows, the button with
    the words beside it, and the small print."""
    offer = current()
    return {
        "kind": kind,
        "lines": [fill(line, offer, **numbers) for line in lines.splitlines() if line.strip()],
        "note": fill(note, offer, **numbers),
        "button": fill(button, offer, **numbers),
        "button_note": fill(button_note, offer, **numbers),
        "small_print": fill(small_print, offer, **numbers),
        "terms_url": TERMS_URL,
    }


def _agreed(card: Card) -> dict[str, str]:
    return {"ads": str(card.ads_a_month), "price": f"${card.price}"}


def offer_for(user: User) -> dict[str, Any] | None:
    """The box the account is offered (spec #1544 "The chat JSON"), or None: for staff,
    while the offer is off, and for an account with a card on file or that has paid. The
    spots number is only words on the box: the offer never closes however many shops took
    it (Julian, Dec 14 2026)."""
    if not is_on() or not ad_limit.limited(user):
        return None
    cards = list(Card.objects.filter(user=user))
    if any(card.paid_at is not None for card in cards):
        return None
    live = next((card for card in cards if card.removed_at is None), None)
    offer = current()
    if live is not None and live.failed_at is not None:
        return _box(
            "retry",
            offer.failed_line,
            offer.failed_button,
            offer.after_small_print,
            **_agreed(live),
        )
    if live is not None:
        return None
    if offer.launched_at is not None:
        return _box(
            "pay",
            offer.after_lines,
            offer.after_button,
            offer.after_small_print,
            note=offer.after_note,
            button_note=offer.after_button_note,
        )
    return _box(
        "card",
        offer.before_lines,
        offer.before_button,
        offer.before_small_print,
        note=offer.before_note,
        button_note=offer.before_button_note,
    )


def _back(site: str, chat: Session | None) -> str:
    """Where Stripe sends the shop back to: the chat it tapped in, else the start page."""
    return f"{site.rstrip('/')}/" if chat is None else f"{site.rstrip('/')}/chats/{chat.pk}"


class NotOffered(Exception):
    """The account can't open a card page now; says why in a plain sentence."""


def _known_customer(user: User) -> str | None:
    """The account's Stripe Customer from its newest Stripe page or card, so one shop stays
    one Customer at Stripe."""
    known = (
        CardPage.objects.filter(user=user).order_by("-opened_at").first()
        or Card.objects.filter(user=user).order_by("-saved_at").first()
    )
    return None if known is None else known.stripe_customer_id


def open_card_page(user: User, chat: Session | None, site: str) -> str:
    """Opens a Stripe card page for the account, keeping what it agrees to now, and answers
    the address to send its browser to. It comes back to `chat`, or to the start page when
    the shop opened it with no chat open."""
    offer = offer_for(user)
    if offer is None or offer["kind"] != "card":
        raise NotOffered("This offer isn't open to this account now.")
    # What the shop agrees to is what it was shown when it tapped.
    tapped, settings_now, terms = timezone.now(), current(), current_terms()
    back = _back(site, chat)
    # Stripe is called with no lock held, so an ad started meanwhile never waits on it.
    page = payments.open_card_page(
        email=user.email,
        customer_id=_known_customer(user),
        success_url=f"{back}?card=saved",
        cancel_url=back,
    )
    with transaction.atomic():
        CardPage.objects.create(
            stripe_id=page.id,
            user=user,
            session=chat,
            stripe_customer_id=page.customer_id,
            terms_version=terms,
            price=settings_now.price,
            ads_a_month=settings_now.ads_a_month,
            opened_at=tapped,
        )
    return page.url


def record(page_id: str) -> Card | None:
    """Keeps the card a finished Stripe page saved, once: the webhook and the check on
    return both call it, in either order. Answers the card, or None while the page isn't
    finished or isn't ours."""
    open_page = CardPage.objects.filter(stripe_id=page_id, recorded_at=None).first()
    if open_page is None:
        found = CardPage.objects.filter(stripe_id=page_id).first()
        if found is None:
            return None
        if found.takes_payment:
            return Card.objects.filter(user=found.user).order_by("-saved_at", "-pk").first()
        return Card.objects.filter(page=found).first()
    if open_page.takes_payment:
        return _record_payment(page_id)
    saved = payments.saved_card(page_id)
    if saved is None:
        return None
    extra = None
    with transaction.atomic():
        page = CardPage.objects.select_for_update().get(stripe_id=page_id)
        if page.recorded_at is not None:
            return Card.objects.filter(page=page).first()
        User.objects.select_for_update().filter(pk=page.user_id).first()
        page.recorded_at = timezone.now()
        page.save(update_fields=["recorded_at"])
        removed_since = Card.objects.filter(user=page.user, removed_at__gte=page.opened_at).exists()
        if _live_card(page.user) is not None or removed_since:
            # Two pages finished, or staff removed the card after this page opened (Stripe
            # may resend a page's call for days): no card comes back, and this one is taken
            # off Stripe.
            extra = saved.payment_method_id
            card = None
        else:
            card = Card.objects.create(
                user=page.user,
                page=page,
                stripe_customer_id=saved.customer_id,
                payment_method_id=saved.payment_method_id,
                brand=saved.brand,
                last4=saved.last4,
                terms_version=page.terms_version,
                price=page.price,
                ads_a_month=page.ads_a_month,
            )
            from . import tasks

            transaction.on_commit(partial(tasks.mail_card_added.delay, card.pk), robust=True)
            if current().launched_at is not None:
                # Its page opened before launch and finished after: charged at once.
                charge_now = partial(tasks.charge_the_cards.delay, card_ids=[card.pk])
                transaction.on_commit(charge_now, robust=True)
    if extra is not None:
        try:
            payments.remove_card(extra)
        except payments.StripeFailed:
            logger.exception("Couldn't take a second saved card %s off Stripe", extra)
    return card


def open_pay_page(user: User, chat: Session | None, site: str) -> str:
    """Opens a Stripe pay page for the account (spec #1544 "Paying in the app"): after launch
    for the price it is shown now, after a failed charge for the price it agreed to. Answers
    the address to send its browser to; it comes back to `chat`, or to the start page when
    none is given."""
    offer = offer_for(user)
    if offer is None or offer["kind"] not in ("pay", "retry"):
        raise NotOffered("Paying isn't open to this account now.")
    failed = _live_card(user) if offer["kind"] == "retry" else None
    if failed is not None:
        terms, price, ads = failed.terms_version, failed.price, failed.ads_a_month
        customer_id: str | None = failed.stripe_customer_id
    else:
        # What the shop agrees to is what it was shown when it tapped.
        settings_now = current()
        terms, price, ads = current_terms(), settings_now.price, settings_now.ads_a_month
        customer_id = _known_customer(user)
    tapped = timezone.now()
    back = _back(site, chat)
    # Stripe is called with no lock held, so an ad started meanwhile never waits on it.
    page = payments.open_pay_page(
        email=user.email,
        customer_id=customer_id,
        amount_dollars=price,
        success_url=f"{back}?card=paid",
        cancel_url=back,
    )
    CardPage.objects.create(
        stripe_id=page.id,
        kind=CardPage.PAY,
        user=user,
        session=chat,
        stripe_customer_id=page.customer_id,
        terms_version=terms,
        price=price,
        ads_a_month=ads,
        opened_at=tapped,
    )
    return page.url


def _record_payment(page_id: str) -> Card | None:
    """Keeps the payment a finished pay page took, once: a failed charge's card is paid; a
    new shop gets a card that is paid. A second payment keeps the
    first and tells staff. Answers the card, or None while the page isn't paid."""
    paid = payments.payment(page_id)
    if paid is None:
        return None
    paid_twice = None
    with transaction.atomic():
        page = CardPage.objects.select_for_update().get(stripe_id=page_id)
        User.objects.select_for_update().filter(pk=page.user_id).first()
        if page.recorded_at is not None:
            return Card.objects.filter(user=page.user).order_by("-saved_at", "-pk").first()
        page.recorded_at = timezone.now()
        page.save(update_fields=["recorded_at"])
        card = _live_card(page.user)
        if card is not None and card.paid_at is not None:
            # Paid twice (another pay page, or the launch-day charge, went through first):
            # the first payment stands, and staff refund this one in Stripe's dashboard.
            paid_twice = card
        elif card is None:
            card = Card.objects.create(
                user=page.user,
                page=page,
                stripe_customer_id=paid.customer_id,
                terms_version=page.terms_version,
                price=page.price,
                ads_a_month=page.ads_a_month,
            )
        elif card.failed_at is None:
            # A card page finished after this pay page opened: the shop agreed to what this
            # page showed, and paid it.
            card.terms_version = page.terms_version
            card.price = page.price
            card.ads_a_month = page.ads_a_month
            card.save(update_fields=["terms_version", "price", "ads_a_month"])
        if paid_twice is None:
            # It closes the account's other open pay pages too.
            has_paid(card, payment_id=paid.payment_id)
    if paid_twice is not None:
        _mail_staff_paid_twice(paid_twice, paid.payment_id)
        return paid_twice
    return Card.objects.get(pk=card.pk)


def _mail_staff_paid_twice(card: Card, second: str) -> None:
    from .emails import send_to_staff

    logger.error("%s paid twice: %s, then %s", card.user.email, card.payment_id, second)
    send_to_staff(
        subject=f"{card.user.email} paid twice",
        lines=[
            f"{card.user.email} paid ${card.price} again after already paying.",
            f"First payment: {card.payment_id}. Second payment: {second}.",
            "Refund the second payment in Stripe's dashboard.",
        ],
    )


def check_on_return(user: User) -> str | None:
    """Back from a Stripe card or pay page: keeps any card it saved or payment it took, and
    answers the saved line when the account has an unpaid card on file now, or None."""
    since = timezone.now() - _PAGE_LIFETIME
    for page in CardPage.objects.filter(user=user, recorded_at=None, opened_at__gte=since):
        try:
            record(page.stripe_id)
        except payments.StripeFailed:
            logger.exception("Couldn't read Stripe card page %s", page.stripe_id)
    card = _live_card(user)
    if card is None or card.paid_at is not None or card.failed_at is not None:
        return None
    return fill(current().saved_line, current(), **_agreed(card))


def mail_staff_card_added(card: Card) -> None:
    """Tells staff a shop added a card, with how many are on file out of the spots."""
    from .emails import send_to_staff

    people = f"{settings.PUBLIC_APP_URL.rstrip('/')}/people"
    send_to_staff(
        subject=f"{card.user.email} added a card",
        lines=[
            f"{card.user.email} added a card for the founding offer "
            f"({card.brand} ending {card.last4}).",
            f"Cards on file: {spots_taken()} of {current().spots} spots.",
            f"See them on People: {people}",
        ],
    )


def has_paid(card: Card, *, payment_id: str) -> None:
    """The account paid with this card: its paid month starts now, with the ads a month it
    agreed to, and the shop gets its receipt. Calling it again for the same payment does
    nothing new."""
    with transaction.atomic():
        card = Card.objects.select_for_update().get(pk=card.pk)
        if card.paid_at is not None and card.payment_id == payment_id:
            return
        card.paid_at = timezone.now()
        card.payment_id = payment_id
        card.failed_at = None
        card.save(update_fields=["paid_at", "payment_id", "failed_at"])
        from .tasks import mail_receipt

        transaction.on_commit(partial(mail_receipt.delay, card.pk), robust=True)
        # However it paid, the account can't pay again on a pay page still open.
        transaction.on_commit(partial(close_open_pay_pages, card.user_id), robust=True)


def close_open_pay_pages(user_id: int) -> None:
    """Expires the account's pay pages that haven't been recorded, at Stripe. A page Stripe
    won't expire has already been paid: recording it tells staff of the second payment."""
    open_pages = CardPage.objects.filter(user_id=user_id, kind=CardPage.PAY, recorded_at=None)
    for page_id in open_pages.values_list("stripe_id", flat=True):
        try:
            payments.close_page(page_id)
        except payments.StripeFailed:
            logger.warning("Couldn't close pay page %s at Stripe", page_id)


def mail_receipt(card: Card) -> None:
    """Sends the shop its receipt, in the words saved on the Offer page."""
    from .emails import send_to_shop

    if card.paid_at is None:
        return
    offer = current()
    month_end = f"{card.paid_at + MONTH:%B} {(card.paid_at + MONTH).day}, {card.paid_at + MONTH:%Y}"
    numbers = {**_agreed(card), "month_end": month_end}
    send_to_shop(
        card.user.email,
        subject=fill(offer.receipt_subject, offer, **numbers),
        body=fill(offer.receipt_body, offer, **numbers),
    )


def remove_card(user: User, by: User) -> bool | None:
    """Staff remove the account's card: its month ends now and it is never charged. The
    card is taken off Stripe after it is removed here, so Stripe can never hold the removal
    up. Answers None when it has no card on file (or it was already charged), else whether
    Stripe took it off too."""
    with transaction.atomic():
        card = Card.objects.select_for_update().filter(user=user, removed_at=None).first()
        if card is None or card.paid_at is not None:
            # A charged card stays as it is, also one charged while this waited on its lock.
            return None
        card.removed_at = timezone.now()
        card.removed_by = by
        card.save(update_fields=["removed_at", "removed_by"])
    if not card.payment_method_id:
        return True
    try:
        payments.remove_card(card.payment_method_id)
    except payments.StripeFailed:
        logger.exception("Removed %s's card here, but Stripe didn't take it off", user.email)
        return False
    return True


def card_state(user: User) -> dict[str, Any] | None:
    """The account's newest card as People shows it, or None when it never had one."""
    card = Card.objects.filter(user=user).order_by("-saved_at", "-pk").first()
    if card is None:
        return None
    if card.removed_at is not None:
        state, at = "removed", card.removed_at
    elif card.paid_at is not None:
        state, at = "paid", card.paid_at
    elif card.failed_at is not None:
        state, at = "failed", card.failed_at
    else:
        state, at = "on_file", card.saved_at
    return {
        "state": state,
        "brand": card.brand,
        "last4": card.last4,
        "at": at,
        "reason": card.failed_reason if state == "failed" else "",
    }


def totals() -> dict[str, int]:
    """The top of People: cards on file, spots, spots taken, paid, failed, dollars paid."""
    live = Card.objects.filter(removed_at=None)
    paid = Card.objects.filter(paid_at__isnull=False)
    return {
        "on_file": live.filter(paid_at=None, failed_at=None).count(),
        "spots": current().spots,
        "taken": spots_taken(),
        "paid": paid.count(),
        "failed": live.filter(paid_at=None, failed_at__isnull=False).count(),
        "paid_usd": paid.aggregate(total=Sum("price"))["total"] or 0,
    }


# Charge the cards (ticket #1547).

# While a run is going, People says so, and a second press starts nothing. Kept in the cache
# under the run's id, refreshed after each card, so a worker that dies mid-run frees the
# button again after this long.
_CHARGING = "accounts:charging-the-cards"
_CHARGING_FOR = 10 * 60

Outcome = Literal["paid", "failed", "unreachable"]


def _to_charge() -> models.QuerySet[Card]:
    """Cards on file that Charge the cards charges: not removed, not paid, not failed. A
    failed card pays in the app instead."""
    return Card.objects.filter(removed_at=None, paid_at=None, failed_at=None)


def charging() -> bool:
    """Whether a run of Charge the cards is going."""
    return bool(cache.get(_CHARGING))


def charge_preview() -> dict[str, Any]:
    """What the confirm step names: how many cards a press charges, and the total."""
    cards = _to_charge()
    return {
        "cards": cards.count(),
        "total_usd": cards.aggregate(total=Sum("price"))["total"] or 0,
        "running": charging(),
        "launched_at": current().launched_at,
    }


def launch() -> datetime:
    """Records when launch happened, on the first press only, and answers it."""
    with transaction.atomic():
        offer = OfferSettings.objects.select_for_update().get(pk=current().pk)
        if offer.launched_at is None:
            offer.launched_at = timezone.now()
            offer.save(update_fields=["launched_at"])
        return offer.launched_at


def start_run() -> str | None:
    """Starts a run: answers its id, or None while another run is going."""
    run = uuid.uuid4().hex
    return run if cache.add(_CHARGING, run, _CHARGING_FOR) else None


def _still(run: str) -> bool:
    """Keeps the run marked as going, and answers whether it is still this run's."""
    if cache.get(_CHARGING) != run:
        return False
    cache.set(_CHARGING, run, _CHARGING_FOR)
    return True


def _end_run(run: str) -> None:
    if cache.get(_CHARGING) == run:
        cache.delete(_CHARGING)


def _card_ref(card: Card) -> str:
    return str(card.pk)


def _charge_key(card: Card) -> str:
    """One per card: Stripe answers a charge sent again with it with the first charge, so a
    second press, a retried task or a second worker never charges it twice."""
    return f"adforge-founding-offer-card-{card.pk}"


@dataclass(frozen=True)
class Charged:
    """One card's charge in a run."""

    email: str
    outcome: Outcome
    dollars: int
    reason: str = ""


def charge(card_id: int) -> Charged | None:
    """Charges the card once, the price its shop agreed to, under a lock on it, so two runs
    never charge it twice (a run that finds it locked leaves it to the other). A charge
    Stripe already made for it is kept, not made again. Paid: the paid month starts and the
    receipt goes. Declined, needing the cardholder, or a card Stripe can't charge: the
    failure and Stripe's reason are kept, the month ends and the shop is emailed. None when
    it is no longer to be charged."""
    with transaction.atomic():
        card = (
            _to_charge()
            .select_for_update(skip_locked=True, of=("self",))
            .select_related("user")
            .filter(pk=card_id)
            .first()
        )
        if card is None:
            return None
        email = card.user.email
        try:
            earlier = payments.paid_charge(
                customer_id=card.stripe_customer_id, card_ref=_card_ref(card)
            )
            done = (
                payments.Charge(paid=True, payment_id=earlier)
                if earlier
                else payments.charge_saved_card(
                    customer_id=card.stripe_customer_id,
                    payment_method_id=card.payment_method_id,
                    dollars=card.price,
                    idempotency_key=_charge_key(card),
                    card_ref=_card_ref(card),
                )
            )
        except payments.StripeFailed as failed:
            logger.exception("Couldn't reach Stripe to charge %s's card", email)
            return Charged(email, "unreachable", card.price, str(failed))
        if done.paid:
            has_paid(card, payment_id=done.payment_id)
            return Charged(email, "paid", card.price)
        card.failed_at = timezone.now()
        card.failed_reason = done.reason
        card.payment_id = done.payment_id
        card.save(update_fields=["failed_at", "failed_reason", "payment_id"])
        from .tasks import mail_failed_charge

        transaction.on_commit(partial(mail_failed_charge.delay, card.pk), robust=True)
        return Charged(email, "failed", card.price, done.reason)


def _charge_one(card_id: int) -> Charged | None:
    """charge(), with any other error kept to this card: it is logged, the card stays on
    file, and the run goes on to the next."""
    try:
        return charge(card_id)
    except Exception as failed:
        logger.exception("Charging card %s failed", card_id)
        card = Card.objects.select_related("user").filter(pk=card_id).first()
        if card is None or card.paid_at is not None or card.failed_at is not None:
            return None
        return Charged(card.user.email, "unreachable", card.price, str(failed))


def charge_the_cards(run: str | None = None, card_ids: list[int] | None = None) -> list[Charged]:
    """Charges every card on file once, one account at a time, then emails staff what came
    of it. `run` is the run a press started; without one this starts its own, and does
    nothing while another run is going. With `card_ids` (a card saved after launch) only
    those are charged, outside any run."""
    if card_ids is not None:
        done = [one for one in map(_charge_one, card_ids) if one is not None]
        if done:
            mail_staff_charged(done)
        return done
    if run is None:
        run = start_run()
        if run is None:
            return []
    done = []
    try:
        ids = list(_to_charge().order_by("saved_at", "pk").values_list("pk", flat=True))
        for card_id in ids:
            if not _still(run):
                # Its time ran out and another run took over: that one charges the rest.
                break
            charged = _charge_one(card_id)
            if charged is not None:
                done.append(charged)
    finally:
        _end_run(run)
        mail_staff_charged(done)
    return done


def mail_staff_charged(done: list[Charged]) -> None:
    """One email to staff when a run ends: paid, failed, the dollars."""
    from .emails import send_to_staff

    paid = [one for one in done if one.outcome == "paid"]
    failed = [one for one in done if one.outcome == "failed"]
    missed = [one for one in done if one.outcome == "unreachable"]
    dollars = sum(one.dollars for one in paid)
    lines = [f"Paid: {len(paid)}, ${dollars} in all.", f"Failed: {len(failed)}."]
    lines += [f"{one.email}: {one.reason}" for one in failed]
    if missed:
        lines.append(
            f"Stripe didn't answer for {len(missed)}: "
            + ", ".join(one.email for one in missed)
            + ". Their cards are still on file: press Charge the cards again."
        )
    lines.append(f"See them on People: {settings.PUBLIC_APP_URL.rstrip('/')}/people")
    send_to_staff(
        subject=f"Charge the cards: {len(paid)} paid, {len(failed)} failed, ${dollars}",
        lines=lines,
    )


def mail_failed_charge(card: Card) -> None:
    """Tells the shop its charge failed, in the words saved on the Offer page, with a link
    back to the chat it added its card in."""
    from .emails import send_to_shop

    if card.failed_at is None or card.paid_at is not None:
        return
    site = settings.PUBLIC_APP_URL.rstrip("/")
    chat = card.page.session_id if card.page is not None else None
    link = f"{site}/chats/{chat}" if chat else f"{site}/"
    offer = current()
    numbers = {**_agreed(card), "link": link}
    send_to_shop(
        card.user.email,
        subject=fill(offer.failed_subject, offer, **numbers),
        body=fill(offer.failed_body, offer, **numbers),
    )
