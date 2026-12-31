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
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser, User
from django.core import signing
from django.core.cache import cache
from django.db import connection, models, transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from . import ad_limit, founder_video, payments
from .models import INVITE_LIFETIME, Card, CardPage, OfferSettings, ShopPrice, TermsVersion

if TYPE_CHECKING:
    from chat.models import Session

logger = logging.getLogger(__name__)

STARTING_TERMS = Path(__file__).parent / "starting_terms.md"

SWITCHES = {"preview_mark": "Show the preview mark to people with no card"}

NUMBERS = {"ads_a_month": "Ads a month", "price": "Price", "spots": "Spots"}

# Every text field, its name on the Offer page, and the placeholders it may use beyond the
# numbers every text may use.
_EVERY_TEXT = {"ads", "price", "spots", "free_ads"}
TEXTS: dict[str, tuple[str, set[str]]] = {
    "before_founder_note": ("Your note before launch", set()),
    "before_lines": ("Lines before launch", set()),
    "before_note": ("Quiet line before launch", set()),
    "before_button": ("Button before launch", set()),
    "before_button_note": ("Words beside the button before launch", set()),
    "before_small_print": ("Small print before launch", {"terms"}),
    "after_founder_note": ("Your note after launch", set()),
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
OPTIONAL = {
    "before_founder_note",
    "before_note",
    "before_button_note",
    "after_founder_note",
    "after_note",
    "after_button_note",
}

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
    """What the Offer page edits: every number, switch and text, the Terms included."""
    terms = current_terms()
    settings: dict[str, Any] = {name: getattr(offer, name) for name in (*NUMBERS, *SWITCHES)}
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


def _switch(field: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise Refused(field, f"{SWITCHES[field]} must be on or off.")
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


def save(changes: dict[str, Any], by: User | None) -> OfferSettings:
    """Keeps every number, switch and text in `changes` (others stay as they are), or none of them
    when one is refused. A changed Terms text becomes a new version; with `terms_version`
    sent, it is refused when that is no longer the newest, so an old page can't undo a newer
    save."""
    numbers = {name: _number(name, changes[name]) for name in NUMBERS if name in changes}
    switches = {name: _switch(name, changes[name]) for name in SWITCHES if name in changes}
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
        for name, value in (numbers | switches | texts).items():
            setattr(offer, name, value)
        offer.save()
        if terms is not None and terms != newest.text:
            TermsVersion.objects.create(number=newest.number + 1, text=terms, saved_by=by)
    return offer


def public_terms(user: User | None = None, *, priced: str = "") -> dict[str, Any]:
    """The Terms as anyone reads them: filled, with when they were last updated. Opened from a
    box, they say the price the box said (`priced`, from `_terms_url`); else a shop signed in
    as `user` reads its own price in them."""
    terms, offer = current_terms(), current()
    numbers = offer.numbers_changed_at
    updated = max(terms.saved_at, numbers) if numbers else terms.saved_at
    own = _price_in(priced)
    if own is None and user is not None:
        own = own_price(user)
    return {"text": fill(terms.text, offer, **_priced(own)), "updated_at": updated}


# A price of its own for one shop, set by staff on People.


def own_price(user: User | None, email: str = "") -> int | None:
    """The price staff set for this account alone, or None when it gets the Offer page's.
    With no account, the one named by `email`, as Payer.cards finds its cards."""
    found = (
        ShopPrice.objects.filter(user=user)
        if user
        else ShopPrice.objects.filter(user__username=email)
    )
    return found.values_list("price", flat=True).first()


def _priced(own: int | None) -> dict[str, str]:
    """What `fill` is given so a text says the shop's own price; nothing when it has none."""
    return {} if own is None else {"price": f"${own}"}


# Signed, so nobody can make a link to Terms that say a price we never offered. The price, not
# the shop's email: a forwarded ad's page must never show whose it is.
_TERMS_PRICE = signing.Signer(salt="accounts.founding_offer.terms_price")


def _terms_url(price: int) -> str:
    """The Terms as the shop offered `price` agrees to them."""
    return f"{TERMS_URL}?price={quote(_TERMS_PRICE.sign(str(price)))}"


def _price_in(priced: str) -> int | None:
    try:
        return int(_TERMS_PRICE.unsign(priced))
    except signing.BadSignature:
        return None


def _price_for(user: User | None, email: str, normal: int) -> int:
    """What the shop is offered: its own price, else the `normal` one."""
    own = own_price(user, email)
    return normal if own is None else own


class AlreadyPaid(Exception):
    """The shop paid already, so its price can't change."""

    detail = "This shop has already paid, so its price can't change."


def set_price(user: User, price: Any, by: User) -> None:
    """Staff give the account a price of its own, or with None the Offer page's again. A card
    it saved and hasn't been charged follows, up or down: staff ask the shop themselves before
    they raise it (Julian, Dec 29 2026). So does a card page it has open; a pay page open at the
    old price is closed.
    Refused for a price that isn't whole dollars, and AlreadyPaid once the shop has paid."""
    own = None if price is None else _number("price", price)
    payer = Payer.of(user)
    with transaction.atomic():
        # The order `record` locks in, so a card kept meanwhile gets the new price or is seen here.
        lock_email(payer.email)
        User.objects.select_for_update().filter(pk=user.pk).first()
        cards = list(payer.cards().select_for_update(of=("self",)))
        if any(card.paid_at is not None for card in cards):
            raise AlreadyPaid
        if own is None:
            ShopPrice.objects.filter(user=user).delete()
        else:
            ShopPrice.objects.update_or_create(user=user, defaults={"price": own, "set_by": by})
        charged = current().price if own is None else own
        for card in cards:
            if card.removed_at is None:
                card.price = charged
                card.save(update_fields=["price"])
        CardPage.objects.filter(
            Q(user=user) | Q(user=None, email=payer.email),
            kind=CardPage.CARD,
            recorded_at=None,
        ).update(price=charged)
        transaction.on_commit(partial(close_open_pay_pages, user.pk, payer.email), robust=True)


@dataclass(frozen=True)
class Price:
    """What an account pays, as staff see it on People."""

    # What it is charged: its card's price once it has one.
    pays: int
    own: int | None
    normal: int


def price_of(user: User) -> Price:
    normal = current().price
    # Its own card before one waiting for its email: that is the one a charge of it takes.
    cards = Payer.of(user).cards().filter(_taken())
    card = cards.order_by(F("user").asc(nulls_last=True), "-saved_at", "-pk").first()
    pays = card.price if card is not None else _price_for(user, "", normal)
    return Price(pays, own_price(user), normal)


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


def _starts(at: datetime, card: Card) -> datetime:
    """When something the card began counts for its account: a card that waited for its
    account counts from the moment it joined it (ticket #1989), so nobody loses days."""
    return max(at, card.joined_at) if card.joined_at is not None else at


def _paid_while_waiting(card: Card) -> bool:
    """Paid, or failed, before it had an account: it never had a month before launch."""
    ended = card.paid_at or card.failed_at
    return card.joined_at is not None and ended is not None and ended <= card.joined_at


@dataclass(frozen=True)
class _FreeMonths:
    """The months a card had before it was charged, back to back from `starts`."""

    card: Card
    starts: datetime
    # How many of them began with this card, not with the one before it.
    begun: int


def _free_months(user: User, now: datetime) -> list[_FreeMonths]:
    """The free months of each of the account's cards, oldest first. A card the shop took off
    itself and added again goes on with the month it was in, so doing that over and over never
    begins a new one."""
    found: list[_FreeMonths] = []
    goes_on: tuple[datetime, int] | None = None
    cards = Card.objects.filter(user=user).select_related("page").order_by("saved_at", "pk")
    for card in cards:
        ends = [at for at in (card.removed_at, card.failed_at, card.paid_at, now) if at]
        saved, end = _starts(card.saved_at, card), min(ends)
        # A card first kept by paying on a pay page never had a month before launch, nor did
        # one paid before it had an account.
        paid_on_page = card.page is not None and card.page.takes_payment
        if end < saved or paid_on_page or _paid_while_waiting(card):
            continue
        starts, before = saved, 0
        if goes_on is not None and saved < goes_on[0] + MONTH * goes_on[1]:
            starts, before = goes_on
        months = (end - starts) // MONTH + 1
        found.append(_FreeMonths(card, starts, months - before))
        by_shop = card.removed_at is not None and card.removed_by_id == user.pk
        goes_on = (starts, months) if by_shop else None
    return found


def month(user: User, now: datetime | None = None) -> Month | None:
    """The account's month now, or None when it has none: no card on file, a removed card, a
    failed charge, or a paid month that has ended."""
    now = now or timezone.now()
    card = _live_card(user)
    if card is None:
        return None
    if card.paid_at is not None:
        paid = _starts(card.paid_at, card)
        ends = paid + MONTH
        return Month("paid", paid, ends, card.ads_a_month) if now < ends else None
    free = next((free for free in _free_months(user, now) if free.card == card), None)
    if free is None or card.failed_at is not None:
        return None
    starts = free.starts + MONTH * ((now - free.starts) // MONTH)
    return Month("free_until_launch", starts, starts + MONTH, card.ads_a_month)


def ads_begun(user: User, now: datetime | None = None) -> int:
    """The ads of every month the account has begun, for the money stop: each 30-day month
    from a card being saved until it was removed, failed or paid, and each paid month."""
    now = now or timezone.now()
    free = sum(each.card.ads_a_month * each.begun for each in _free_months(user, now))
    paid = Card.objects.filter(user=user, paid_at__isnull=False).aggregate(ads=Sum("ads_a_month"))[
        "ads"
    ]
    return free + (paid or 0)


def _taken() -> Q:
    return Q(removed_at=None) | Q(paid_at__isnull=False)


def spots_taken() -> int:
    """Accounts with a card on file or that have paid, and emails with such a card waiting
    for their account, for staff to read; a removed card isn't counted. Nothing is gated on
    it."""
    taken = Card.objects.filter(_taken())
    accounts = taken.filter(user__isnull=False).values("user").distinct().count()
    return accounts + taken.filter(user=None).values("email").distinct().count()


def _box(
    kind: str,
    lines: str,
    button: str,
    small_print: str,
    *,
    founder_note: str = "",
    note: str = "",
    button_note: str = "",
    price: int | None = None,
    **numbers: str,
) -> dict[str, Any]:
    """A box as the shop sees it: Julian's note at its top, with his video beside it when one is
    saved; the first line its headline and
    each other line a row, "lead | detail", which the page splits; the quiet note under the
    rows, the button with the words beside it, and the small print. `price` is said in place
    of the Offer page's when the shop has another."""
    offer = current()
    numbers |= _priced(price)
    return {
        "kind": kind,
        "founder_note": fill(founder_note, offer, **numbers),
        "video": founder_video.for_box() if founder_note.strip() else None,
        "lines": [fill(line, offer, **numbers) for line in lines.splitlines() if line.strip()],
        "note": fill(note, offer, **numbers),
        "button": fill(button, offer, **numbers),
        "button_note": fill(button_note, offer, **numbers),
        "small_print": fill(small_print, offer, **numbers),
        "terms_url": TERMS_URL if price in (None, offer.price) else _terms_url(price),
    }


def _agreed(card: Card) -> dict[str, str]:
    """The numbers the card is charged by, as texts say them."""
    return {"ads": str(card.ads_a_month), "price": f"${card.price}"}


def offer_for(user: User) -> dict[str, Any] | None:
    """The box the account is offered (spec #1544 "The chat JSON"), or None: for staff,
    while the offer is off, and for an account with a card on file or that has paid. The
    spots number is only words on the box: the offer never closes however many shops took
    it (Julian, Dec 14 2026)."""
    if not is_on() or not ad_limit.limited(user):
        return None
    return _offer(list(Payer.of(user).cards()), own_price(user))


def download_open(box: dict[str, Any] | None) -> bool:
    """The one rule for who may download a video the Producer made (spec #2083): whoever is
    offered no box, by `offer_for` for an account or `pay_link.box_for` for an email. So staff
    and every shop with a card on file or a payment may, everyone may while the offer is off,
    and whoever may not always has a box to open."""
    return box is None or not is_on()


def preview_mark_on() -> bool:
    """Whether anybody watches preview copies: the switch on the Offer page is on, and the
    offer, without which nobody is locked."""
    return is_on() and current().preview_mark


def sees_preview(viewer: AbstractBaseUser | AnonymousUser | None) -> bool:
    """Whether this viewer of the app gets a finished ad's preview copy and is refused its
    clean file: the switch is on and they may not download it. Someone signed out never may."""
    if not preview_mark_on():
        return False
    return not isinstance(viewer, User) or not download_open(offer_for(viewer))


def _offer(cards: list[Card], own: int | None = None) -> dict[str, Any] | None:
    """The box offered to whoever has these cards, an account or an email waiting for one, at
    its `own` price when staff set one."""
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
            price=live.price,
            ads=str(live.ads_a_month),
        )
    if live is not None:
        return None
    if offer.launched_at is not None:
        return _box(
            "pay",
            offer.after_lines,
            offer.after_button,
            offer.after_small_print,
            founder_note=offer.after_founder_note,
            note=offer.after_note,
            button_note=offer.after_button_note,
            price=own,
        )
    return _box(
        "card",
        offer.before_lines,
        offer.before_button,
        offer.before_small_print,
        founder_note=offer.before_founder_note,
        note=offer.before_note,
        button_note=offer.before_button_note,
        price=own,
    )


def _back(site: str, chat: Session | None) -> str:
    """Where Stripe sends the shop back to: the chat it tapped in, else the start page."""
    return f"{site.rstrip('/')}/" if chat is None else f"{site.rstrip('/')}/chats/{chat.pk}"


class NotOffered(Exception):
    """The account can't open a card page now; says why in a plain sentence."""


def _known_customer(user: User | None, email: str = "") -> str | None:
    """The shop's Stripe Customer from its newest Stripe page or card, so one shop stays
    one Customer at Stripe: the account's, or an email's with no account yet."""
    mine = Q(user=user) if user is not None else Q(user=None, email=email)
    known = (
        CardPage.objects.filter(mine).order_by("-opened_at").first()
        or Card.objects.filter(mine).order_by("-saved_at").first()
    )
    return None if known is None else known.stripe_customer_id


@dataclass(frozen=True)
class Payer:
    """Who a Stripe page is opened for: an account, or (from the pay link) an email with no
    account yet (ticket #1989)."""

    user: User | None
    email: str
    # The email Stripe's page is given in place of `email`, when whoever opens it may be a
    # stranger who mustn't read the account's own. Then no Stripe Customer is reused, since the
    # page would show that one's email.
    shown_as: str = ""
    # The browser's viewer id, when nobody is signed in on it.
    viewer: str = ""

    @classmethod
    def of(cls, user: User) -> Payer:
        return cls(user, (user.email or user.username).lower())

    def cards(self) -> models.QuerySet[Card]:
        """Every card of the shop: its account's, and those waiting for its email. Both can be
        there while an email typed on a shop's own link waits for its owner's password (ADR
        0055), and however the shop came in it must never be charged for two."""
        waiting = Q(user=None, email=self.email)
        if self.user is not None:
            return Card.objects.filter(Q(user=self.user) | waiting)
        return Card.objects.filter(Q(user__username=self.email) | waiting)


@dataclass(frozen=True)
class Return:
    """Where Stripe sends the browser back to: when the page finished, and when it was left."""

    success_url: str
    cancel_url: str
    # The pay link's: the done page on /pay finds the page by it.
    done_token: str | None = None


def _open_card(payer: Payer, chat: Session | None, back: Return) -> str:
    """Opens a Stripe card page for the payer, keeping what it agrees to now, and answers
    the address to send its browser to."""
    # What the shop agrees to is what it was shown when it tapped.
    tapped, settings_now, terms = timezone.now(), current(), current_terms()
    # Stripe is called with no lock held, so an ad started meanwhile never waits on it.
    page = payments.open_card_page(
        email=payer.shown_as or payer.email,
        customer_id=None if payer.shown_as else _known_customer(payer.user, payer.email),
        success_url=back.success_url,
        cancel_url=back.cancel_url,
    )
    with transaction.atomic():
        # Under set_price's lock: it moves this page's price once it is here, else the price it
        # set is read here.
        lock_email(payer.email)
        CardPage.objects.create(
            stripe_id=page.id,
            user=payer.user,
            email=payer.email,
            done_token=back.done_token,
            session=chat,
            stripe_customer_id=page.customer_id,
            terms_version=terms,
            price=_price_for(payer.user, payer.email, settings_now.price),
            ads_a_month=settings_now.ads_a_month,
            opened_at=tapped,
            viewer=payer.viewer,
        )
    return page.url


def open_card_page(user: User, chat: Session | None, site: str) -> str:
    """Opens a Stripe card page for the account, keeping what it agrees to now, and answers
    the address to send its browser to. It comes back to `chat`, or to the start page when
    the shop opened it with no chat open."""
    offer = offer_for(user)
    if offer is None or offer["kind"] != "card":
        raise NotOffered("This offer isn't open to this account now.")
    back = _back(site, chat)
    return _open_card(Payer.of(user), chat, Return(f"{back}?card=saved", back))


def account_with(email: str) -> User | None:
    """The account named by `email` (accounts are named by their lower-cased email). None for
    one made by a shop's own link with a typed email, until the email's owner sets a password:
    a card for that email waits for them (ADR 0055)."""
    account = User.objects.filter(username=email.strip().lower()).first() if email else None
    link = getattr(account, "shop_link", None)
    if account is None or (link is not None and link.email_typed and not link.taken_over):
        return None
    return account


def lock_email(email: str) -> None:
    """Holds every keeping of a card for `email`, and every account made with it, until the
    caller's transaction ends, so a card kept while its account is being made still joins
    it. Call inside a transaction."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"pay:{email}"])


def _payer_of(page: CardPage) -> Payer:
    """Whose card the page keeps, now: its account, or the account made since with its
    email, else the email. A page whose account was made since is given it."""
    if page.user_id is not None:
        return Payer(page.user, page.email)
    account = account_with(page.email)
    if account is not None:
        page.user = account
        page.save(update_fields=["user"])
    return Payer(account, page.email)


def _lock_payer(page: CardPage) -> Payer:
    """_payer_of, with the email and any account locked until the transaction ends."""
    lock_email(page.email)
    payer = _payer_of(page)
    if payer.user is not None:
        User.objects.select_for_update().filter(pk=payer.user.pk).first()
    return payer


def _kept(page: CardPage) -> Card | None:
    """The card a recorded page kept, or the payer's newest card for a pay page."""
    if not page.takes_payment:
        return Card.objects.filter(page=page).first()
    return _payer_of(page).cards().order_by("-saved_at", "-pk").first()


def record(page_id: str) -> Card | None:
    """Keeps the card a finished Stripe page saved, once: the webhook, the check on return
    and the pay link's done page all call it, in any order. Answers the card, or None while
    the page isn't finished or isn't ours. A page for an email with no account keeps a card
    that waits for it (ticket #1989)."""
    open_page = CardPage.objects.filter(stripe_id=page_id, recorded_at=None).first()
    if open_page is None:
        found = CardPage.objects.filter(stripe_id=page_id).first()
        return None if found is None else _kept(found)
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
        payer = _lock_payer(page)
        page.recorded_at = timezone.now()
        page.save(update_fields=["recorded_at"])
        cards = payer.cards()
        removed_since = cards.filter(removed_at__gte=page.opened_at).exists()
        if cards.filter(removed_at=None).exists() or removed_since:
            # Two pages finished, or the card was removed, by staff or the shop, after this page
            # opened (Stripe may resend a page's call for days): no card comes back, and this
            # one is taken off Stripe.
            extra = saved.payment_method_id
            card = None
        else:
            card = Card.objects.create(
                user=payer.user,
                email=payer.email,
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
            elif payer.user is None:
                # No account yet: the shop is emailed a link to make it.
                mail = partial(tasks.mail_make_your_account.delay, card.pk)
                transaction.on_commit(mail, robust=True)
    if extra is not None:
        try:
            payments.remove_card(extra)
        except payments.StripeFailed:
            logger.exception("Couldn't take a second saved card %s off Stripe", extra)
    return card


def _open_pay(payer: Payer, kind: str, chat: Session | None, back: Return) -> str:
    """Opens a Stripe pay page for the payer: after launch (`kind` "pay") for the price it
    is shown now, after a failed charge ("retry") for its card's price. Answers the address to
    send its browser to."""
    failed = payer.cards().filter(removed_at=None).first() if kind == "retry" else None
    if failed is not None:
        terms, price, ads = failed.terms_version, failed.price, failed.ads_a_month
        customer_id: str | None = failed.stripe_customer_id
    else:
        # What the shop agrees to is what it was shown when it tapped.
        settings_now = current()
        terms, ads = current_terms(), settings_now.ads_a_month
        price = _price_for(payer.user, payer.email, settings_now.price)
        customer_id = _known_customer(payer.user, payer.email)
    tapped = timezone.now()
    # Stripe is called with no lock held, so an ad started meanwhile never waits on it.
    page = payments.open_pay_page(
        email=payer.shown_as or payer.email,
        customer_id=None if payer.shown_as else customer_id,
        amount_dollars=price,
        success_url=back.success_url,
        cancel_url=back.cancel_url,
    )
    with transaction.atomic():
        # Under set_price's lock: it closes this page once it is here, else its change shows here.
        lock_email(payer.email)
        if failed is not None:
            now = Card.objects.values_list("price", flat=True).get(pk=failed.pk)
        else:
            now = _price_for(payer.user, payer.email, settings_now.price)
        CardPage.objects.create(
            stripe_id=page.id,
            kind=CardPage.PAY,
            user=payer.user,
            email=payer.email,
            done_token=back.done_token,
            session=chat,
            stripe_customer_id=page.customer_id,
            terms_version=terms,
            price=price,
            ads_a_month=ads,
            opened_at=tapped,
            viewer=payer.viewer,
        )
    if now != price:
        # Staff changed the price while Stripe opened the page: one at the new price instead.
        close_open_pay_pages(payer.user.pk if payer.user else None, payer.email)
        return _open_pay(payer, kind, chat, back)
    return page.url


def open_pay_page(user: User, chat: Session | None, site: str) -> str:
    """Opens a Stripe pay page for the account (spec #1544 "Paying in the app"): after launch
    for the price it is shown now, after a failed charge for its card's price. Answers
    the address to send its browser to; it comes back to `chat`, or to the start page when
    none is given."""
    offer = offer_for(user)
    if offer is None or offer["kind"] not in ("pay", "retry"):
        raise NotOffered("Paying isn't open to this account now.")
    back = _back(site, chat)
    return _open_pay(Payer.of(user), offer["kind"], chat, Return(f"{back}?card=paid", back))


def _record_payment(page_id: str) -> Card | None:
    """Keeps the payment a finished pay page took, once: a failed charge's card is paid; a
    new shop (or an email with no account yet) gets a card that is paid. A second payment
    keeps the first and tells staff. Answers the card, or None while the page isn't paid."""
    paid = payments.payment(page_id)
    if paid is None:
        return None
    paid_twice = None
    with transaction.atomic():
        page = CardPage.objects.select_for_update().get(stripe_id=page_id)
        payer = _lock_payer(page)
        if page.recorded_at is not None:
            return payer.cards().order_by("-saved_at", "-pk").first()
        page.recorded_at = timezone.now()
        page.save(update_fields=["recorded_at"])
        card = payer.cards().filter(removed_at=None).first()
        if card is not None and card.paid_at is not None:
            # Paid twice (another pay page, or the launch-day charge, went through first):
            # the first payment stands, and staff refund this one in Stripe's dashboard.
            paid_twice = card
        elif card is None:
            card = Card.objects.create(
                user=payer.user,
                email=payer.email,
                page=page,
                stripe_customer_id=paid.customer_id,
                terms_version=page.terms_version,
                price=page.price,
                ads_a_month=page.ads_a_month,
            )
            if payer.user is None:
                from . import tasks

                transaction.on_commit(partial(tasks.mail_card_added.delay, card.pk), robust=True)
        else:
            # A card page finished after this pay page opened, or staff changed the price of a
            # failed card: the shop agreed to what this page showed, and paid it.
            card.terms_version = page.terms_version
            card.price = page.price
            card.ads_a_month = page.ads_a_month
            card.save(update_fields=["terms_version", "price", "ads_a_month"])
        if paid_twice is None:
            # It closes the payer's other open pay pages too.
            has_paid(card, payment_id=paid.payment_id)
            if payer.user is not None and card.user_id is None:
                # A card that waited, paid by its account signed in: the account's from now.
                Card.objects.filter(pk=card.pk).update(user=payer.user, joined_at=timezone.now())
    if paid_twice is not None:
        _mail_staff_paid_twice(paid_twice, paid.payment_id)
        return paid_twice
    return Card.objects.get(pk=card.pk)


def email_of(card: Card) -> str:
    """Whom the card belongs to: its account's email, or the email it waits for."""
    if card.user_id is not None and card.user is not None:
        return card.user.email or card.user.username
    return card.email


def _mail_staff_paid_twice(card: Card, second: str) -> None:
    from .emails import send_to_staff

    email = email_of(card)
    logger.error("%s paid twice: %s, then %s", email, card.payment_id, second)
    send_to_staff(
        subject=f"{email} paid twice",
        lines=[
            f"{email} paid ${card.price} again after already paying.",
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
    email = email_of(card)
    waiting = " (no account yet)" if card.user_id is None else ""
    what = f"({card.brand} ending {card.last4})" if card.last4 else f"(paid ${card.price})"
    send_to_staff(
        subject=f"{email} added a card{waiting}",
        lines=[
            f"{email}{waiting} added a card for the founding offer {what}.",
            f"Cards on file: {spots_taken()} of {current().spots} spots.",
            f"See them on Free ads and cards: {people}",
        ],
    )


# What staff do when a card was removed here and Stripe couldn't be asked about it.
STRIPE_SILENT = (
    "Stripe didn't answer: in Stripe's dashboard, remove the card too and look for a payment from"
    " it. If it was charged, refund it there."
)


def mail_staff_card_removed(user: User, stripe_took_it_off: bool) -> None:
    """Tells staff a shop removed its own card."""
    from .emails import send_to_staff

    email = user.email or user.username
    lines = [
        f"{email} removed its card in the app. AdForge won't charge it, and downloading is locked"
        " again until it adds one.",
        f"Cards on file: {spots_taken()} of {current().spots} spots.",
        f"See them on Free ads and cards: {settings.PUBLIC_APP_URL.rstrip('/')}/people",
    ]
    if not stripe_took_it_off:
        lines.insert(1, STRIPE_SILENT)
    send_to_staff(subject=f"{email} removed its card", lines=lines)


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
        email = card.email
        transaction.on_commit(partial(close_open_pay_pages, card.user_id, email), robust=True)


def close_open_pay_pages(user_id: int | None, email: str = "") -> None:
    """Expires the account's pay pages that haven't been recorded, at Stripe, or an email's
    with no account yet, and those of a card waiting for the account. A page Stripe won't
    expire has already been paid: recording it tells staff of the second payment."""
    mine = Q(user_id=user_id) if user_id is not None else Q(user__username=email)
    if email:
        mine |= Q(user=None, email=email)
    open_pages = CardPage.objects.filter(mine, kind=CardPage.PAY, recorded_at=None)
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
    if card.user_id is None:
        # Its paid month starts when the account is made, so no date can be promised yet.
        month_end = "30 days after you make your account"
    else:
        ends = _starts(card.paid_at, card) + MONTH
        month_end = f"{ends:%B} {ends.day}, {ends:%Y}"
    numbers = {**_agreed(card), "month_end": month_end}
    body = fill(offer.receipt_body, offer, **numbers)
    if card.user_id is None:
        body += "\n\n" + _make_your_account_line(card.email)
    send_to_shop(email_of(card), subject=fill(offer.receipt_subject, offer, **numbers), body=body)


def remove_card(user: User, by: User) -> bool | None:
    """Staff remove the account's card: its month ends now and it is never charged. The
    card is taken off Stripe after it is removed here, so Stripe can never hold the removal
    up. Answers None when it has no card on file (or it was already charged), else whether
    Stripe answered: it took the card off too and had never charged it."""
    return _remove(Payer.of(user).cards(), by)


def remove_waiting_card(email: str, by: User) -> bool | None:
    """remove_card, for a card waiting for an account made with `email` (ticket #1989)."""
    return _remove(Payer(None, email.strip().lower()).cards(), by)


def remove_my_card(user: User) -> bool:
    """The shop removes its own card, as remove_card does, and staff are emailed. Only a card of
    this account: one waiting for its email may be somebody else's (ADR 0055). Answers whether
    the card is off: False only when it was already charged."""
    mine = Card.objects.filter(user=user)
    stripe_answered = _remove(mine, user)
    if stripe_answered is None:
        # Removed before, in another tab, is what the shop wants too.
        return not mine.filter(removed_at=None).exists()
    from . import tasks

    # The card is off by now, so a queue that is down mustn't answer the shop that it isn't.
    mail = partial(tasks.mail_card_removed.delay, user.pk, stripe_answered)
    transaction.on_commit(mail, robust=True)
    return True


def _remove(cards: models.QuerySet[Card], by: User) -> bool | None:
    with transaction.atomic():
        card = cards.select_for_update(of=("self",)).filter(removed_at=None).first()
        if card is None or card.paid_at is not None:
            # A charged card stays as it is, also one charged while this waited on its lock.
            return None
        never_charged = True
        if card.payment_method_id:
            # A charge whose answer was lost left it on file: it has paid, so it stays.
            try:
                earlier = payments.paid_charge(
                    customer_id=card.stripe_customer_id, card_ref=_card_ref(card)
                )
            except payments.StripeFailed:
                logger.exception("Couldn't ask Stripe whether %s's card has paid", email_of(card))
                never_charged = False
            else:
                if earlier is not None:
                    _was_charged(card, earlier)
                    return None
        card.removed_at = timezone.now()
        card.removed_by = by
        card.save(update_fields=["removed_at", "removed_by"])
    if not card.payment_method_id:
        return True
    try:
        payments.remove_card(card.payment_method_id)
    except payments.StripeFailed:
        logger.exception("Removed %s's card here, but Stripe didn't take it off", email_of(card))
        return False
    return never_charged


def _was_charged(card: Card, earlier: payments.PaidCharge) -> None:
    """Keeps a payment Stripe took from the card whose answer was lost, at what it took: staff
    may have changed the price since."""
    if card.price != earlier.dollars:
        card.price = earlier.dollars
        card.save(update_fields=["price"])
    has_paid(card, payment_id=earlier.payment_id)


def card_state(user: User) -> dict[str, Any] | None:
    """The account's newest card as People shows it, or None when it never had one."""
    return _state_of(Card.objects.filter(user=user).order_by("-saved_at", "-pk").first())


def _state_of(card: Card | None) -> dict[str, Any] | None:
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

Outcome = Literal["paid", "failed", "unreachable", "repriced"]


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


def charge(card_id: int, confirmed: int | None = None) -> Charged | None:
    """Charges the card its price once, under a lock on it, so two runs
    never charge it twice (a run that finds it locked leaves it to the other). A charge
    Stripe already made for it is kept, at what it took. Paid: the paid month starts and the
    receipt goes. Declined, needing the cardholder, or a card Stripe can't charge: the
    failure and Stripe's reason are kept, the month ends and the shop is emailed. None when
    it is no longer to be charged. `confirmed` is the price staff said yes to: at any other
    nothing is charged ("repriced")."""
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
        email = email_of(card)
        if confirmed is not None and card.price != confirmed:
            return Charged(email, "repriced", card.price)
        try:
            earlier = payments.paid_charge(
                customer_id=card.stripe_customer_id, card_ref=_card_ref(card)
            )
            if earlier is not None:
                _was_charged(card, earlier)
                return Charged(email, "paid", card.price)
            done = payments.charge_saved_card(
                customer_id=card.stripe_customer_id,
                payment_method_id=card.payment_method_id,
                dollars=card.price,
                idempotency_key=_charge_key(card),
                card_ref=_card_ref(card),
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


def _charge_one(card_id: int, confirmed: int | None = None) -> Charged | None:
    """charge(), with any other error kept to this card: it is logged, the card stays on
    file, and the run goes on to the next."""
    try:
        return charge(card_id, confirmed)
    except Exception as failed:
        logger.exception("Charging card %s failed", card_id)
        card = Card.objects.select_related("user").filter(pk=card_id).first()
        if card is None or card.paid_at is not None or card.failed_at is not None:
            return None
        return Charged(email_of(card), "unreachable", card.price, str(failed))


def charge_shop(user: User, confirmed: int) -> Charged | None:
    """Staff charge this account's card the price they `confirmed` now, on any day and whether or
    not AdForge has launched, which it doesn't change (ADR 0073). None when it has no card
    to charge, or another press is charging it."""
    return _charge_first(Card.objects.filter(user=user), confirmed)


def charge_waiting_card(email: str, confirmed: int) -> Charged | None:
    """charge_shop, for a card waiting for an account made with `email`."""
    waiting = Card.objects.filter(user=None, email=email.strip().lower())
    return _charge_first(waiting, confirmed)


def _charge_first(cards: models.QuerySet[Card], confirmed: int) -> Charged | None:
    card = (cards & _to_charge()).order_by("-saved_at", "-pk").first()
    return None if card is None else _charge_one(card.pk, confirmed)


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
    lines.append(f"See them on Free ads and cards: {settings.PUBLIC_APP_URL.rstrip('/')}/people")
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
    if card.user_id is None:
        # No account to sign in to: it pays on the pay link, for the price it agreed to.
        link = pay_link(card.email)
    else:
        link = f"{site}/chats/{chat}" if chat else f"{site}/"
    offer = current()
    numbers = {**_agreed(card), "link": link}
    send_to_shop(
        email_of(card),
        subject=fill(offer.failed_subject, offer, **numbers),
        body=fill(offer.failed_body, offer, **numbers),
    )


# The pay link (ticket #1989): one public page, /pay, where a shop with or without an account
# adds its card for its email. A card for an email with no account waits for it.


def pay_link(email: str = "", *, site: str = "") -> str:
    """The pay link, filled in with `email` when one is given."""
    site = (site or settings.PUBLIC_APP_URL).rstrip("/")
    return f"{site}/pay?email={quote(email)}" if email else f"{site}/pay"


def make_your_account_link(email: str) -> str:
    """A link that makes the account for `email`: an emailed invite (14 days), reusing one
    the app made for it that is still open."""
    from .api import invite_link
    from .models import Invite

    open_since = timezone.now() - INVITE_LIFETIME + timedelta(days=1)
    invite = (
        Invite.objects.filter(email=email, made_by=None, used_at=None, made_at__gt=open_since)
        .order_by("-made_at")
        .first()
    ) or Invite.objects.create(email=email)
    return invite_link(settings.PUBLIC_APP_URL, invite)


def _make_your_account_line(email: str) -> str:
    return (
        "Make your account with this email to start making video ads: "
        f"{make_your_account_link(email)} The link works for 14 days. After that, sign up with"
        " this same email and your account starts with your card on it."
    )


def mail_make_your_account(card: Card) -> None:
    """Tells a shop whose card waits for an account that it is saved, with a link to make
    the account. Not sent once the account is made."""
    from .emails import send_to_shop

    if card.user_id is not None or card.removed_at is not None:
        return
    send_to_shop(
        card.email,
        subject="Your card is saved: make your AdForge account",
        body="Your card is saved for AdForge. "
        + _make_your_account_line(card.email)
        + "\n\nQuestions? Email hello@adforge.media.",
    )


def take_waiting_card(user: User) -> None:
    """A new account made with an email takes the card waiting for it, and the email's open
    pages: the card's months, or its paid month, start now. Called by every way an account
    is made, inside its transaction."""
    email = (user.username or user.email).lower()
    lock_email(email)
    waiting = Card.objects.filter(user=None, email=email)
    if Card.objects.filter(user=user, removed_at=None).exists():
        # It has a card already (made at the same moment another way): a live waiting card
        # stays for staff to sort out.
        waiting = waiting.exclude(removed_at=None)
    waiting.update(user=user, joined_at=timezone.now())
    CardPage.objects.filter(user=None, email=email).update(user=user)


def waiting_cards() -> list[dict[str, Any]]:
    """Cards waiting for an account, one row per email, as People shows them, newest first.
    A removed card no longer waits, so it has no row."""
    rows: dict[str, dict[str, Any]] = {}
    for card in Card.objects.filter(user=None, removed_at=None).order_by("-saved_at", "-pk"):
        if card.email not in rows:
            rows[card.email] = {
                "email": card.email,
                "price": card.price,
                "card": _state_of(card),
            }
    return list(rows.values())
