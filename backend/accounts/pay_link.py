"""The pay link (ticket #1989): one public page, /pay, where a shop adds its card for the
founding offer with only its email, whether it has an account or not.

An email with an account opens what that account's own offer box opens (card, pay or retry
page). An email with no account opens the same page for the email: what it keeps waits for
the account made later with that email (founding_offer.take_waiting_card). Back from Stripe,
the done page keeps what the page saved and, while no account has the email, makes it with
one password.
"""

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal

from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import founding_offer
from .founding_offer import Payer, Return
from .models import Card, CardPage, PendingSignUp, new_token

# Said for an email that is offered nothing, without telling whether it has an account.
NOTHING = (
    "A card is already saved for this email, or it doesn't need one. Questions? Email"
    " hello@adforge.media."
)
NOT_OPEN = "Paying isn't open right now."
# How long after the Stripe page opened the done page can still make the account.
MAKE_ACCOUNT_WITHIN = timedelta(hours=24)
PAID_LINE = "Your payment went through. You have unlimited video ads for one month."


def _waiting_payer(email: str) -> Payer:
    return Payer(None, email)


def box_for(email: str, signed_in: User | None = None) -> tuple[Payer, dict[str, Any] | None]:
    """Who pays for `email`, and the box it is offered: its account's own box, or for an
    email with no account the box a new account gets (retry after a failed charge of its
    waiting card, none while one waits). `signed_in` is the email's account when this
    browser is signed in to it: it pays as in the app, also with an email only typed on a
    shop's own link (ADR 0055)."""
    email = email.strip().lower()
    account = signed_in or founding_offer.account_with(email)
    if account is not None:
        return Payer.of(account), founding_offer.offer_for(account)
    payer = _waiting_payer(email)
    own = founding_offer.own_price(None, payer.email)
    return payer, founding_offer._offer(list(payer.cards()), own)


def new_account_box(email: str = "") -> dict[str, Any] | None:
    """The box a new account sees now: card before launch, pay after. It says the price staff
    set for the shop with this email, if any, and nothing else about the email."""
    return founding_offer._offer([], founding_offer.own_price(None, email.strip().lower()))


@dataclass(frozen=True)
class Opened:
    """A Stripe page opened from the pay link: where to send the browser, and the token
    its done page goes by."""

    url: str
    token: str


def open_for(
    email: str, site: str, signed_in: User | None = None, *, viewer: str = ""
) -> Opened | None:
    """Opens the Stripe page `email` is offered, or None when it is offered nothing (a card
    on file or paid, staff, or a card waiting)."""
    token, base = new_token(), site.rstrip("/")
    back = Return(f"{base}/pay?done={token}", founding_offer.pay_link(email, site=base), token)
    return _open(email, back, token, signed_in, viewer=viewer)


def open_from(
    email: str, page: str, account: User | None = None, *, shown_as: str = "", viewer: str = ""
) -> Opened | None:
    """open_for, coming back to `page` with the token as `?card=`, finished or left. `account`
    pays when it is given; `shown_as` is then the email its Stripe page shows instead of the
    account's own, for a browser not signed in to it."""
    token = new_token()
    back = f"{page}?card={token}"
    return _open(email, Return(back, back, token), token, account, shown_as, viewer)


def _open(
    email: str,
    back: Return,
    token: str,
    signed_in: User | None,
    shown_as: str = "",
    viewer: str = "",
) -> Opened | None:
    payer, box = box_for(email, signed_in)
    if box is None:
        return None
    payer = replace(payer, shown_as=shown_as, viewer=viewer)
    if box["kind"] == "card":  # The kinds: "card", "pay" or "retry".
        return Opened(founding_offer._open_card(payer, None, back), token)
    return Opened(founding_offer._open_pay(payer, box["kind"], None, back), token)


@dataclass(frozen=True)
class Done:
    """What the done page shows. `state`: "account" (the email has an account: Open
    AdForge), "make_account" (no account yet: choose a password), "later" (no account,
    too late to make it here: the emailed link or sign-up), "set_password" (an account with
    no password yet: the emailed link gives it one, and the card) or "not_finished" (back to
    the pay page)."""

    state: Literal["account", "make_account", "later", "set_password", "not_finished"]
    email: str
    line: str = ""


def _page(token: str) -> CardPage | None:
    return CardPage.objects.filter(done_token=token).first() if token else None


def _line(card: Card) -> str:
    offer = founding_offer.current()
    numbers = founding_offer._agreed(card)
    if card.paid_at is not None:
        return founding_offer.fill(PAID_LINE, offer, **numbers)
    return founding_offer.fill(offer.saved_line, offer, **numbers)


def _kept_card(page: CardPage) -> Card | None:
    """Keeps what the page saved or paid (once, as the webhook does), and answers the card,
    or None while the page isn't finished."""
    card = founding_offer.record(page.stripe_id)
    if card is None or card.failed_at is not None or card.removed_at is not None:
        # Not finished, failed, or removed by staff since: nothing kept to show or to give.
        return None
    return card


def keep(token: str) -> str | None:
    """Keeps what the page opened with this token saved or paid, and answers the line that
    says so, or None while it isn't finished or the token names none."""
    page = _page(token)
    card = _kept_card(page) if page else None
    return _line(card) if card else None


def done(token: str, browser: str | None) -> Done | None:
    """The done page for a pay link page, or None when the token names none. Only the
    browser that opened the page (`browser`: its BROWSER_COOKIE) is offered to make the
    account here."""
    page = _page(token)
    if page is None:
        return None
    card = _kept_card(page)
    if card is None:
        return Done("not_finished", page.email)
    if card.user_id is not None:
        return Done("account", page.email, _line(card))
    if User.objects.filter(username=page.email).exists():
        # Made by a shop's own link with a typed email (ADR 0055): the emailed link proves it.
        return Done("set_password", page.email, _line(card))
    if timezone.now() - page.opened_at > MAKE_ACCOUNT_WITHIN or browser != token:
        return Done("later", page.email, _line(card))
    return Done("make_account", page.email, _line(card))


class Refused(Exception):
    """The done page can't make the account; says why in a plain sentence."""

    def __init__(self, field: str, messages: list[str]) -> None:
        super().__init__(" ".join(messages))
        self.field = field
        self.messages = messages


# The cookie the browser that tapped the pay link's button keeps: only it can make the
# account on the done page, not a forwarded link.
BROWSER_COOKIE = "adforge_pay"


def make_account(token: str, password: str, browser: str | None) -> User:
    """Makes the account for the done page's email, with this password, and gives it the
    card waiting for it. Only for a finished page opened within MAKE_ACCOUNT_WITHIN by this
    browser (`browser`: its BROWSER_COOKIE), and only while no account has the email."""
    page = _page(token)
    if page is None or browser != token:
        raise Refused(
            "detail",
            [
                "Open this page in the browser you added your card in, or use the link we"
                " emailed you."
            ],
        )
    if timezone.now() - page.opened_at > MAKE_ACCOUNT_WITHIN:
        raise Refused("detail", ["This link has run out. Use the link we emailed you."])
    if _kept_card(page) is None:
        raise Refused("detail", ["Your card isn't saved yet. Go back and add it first."])
    email = page.email
    user = User(username=email, email=email, is_staff=False)
    try:
        validate_password(password, user)
    except ValidationError as refused:
        raise Refused("password", list(refused.messages)) from refused
    user.set_password(password)
    taken = Refused("detail", ["That email already has an account. Sign in instead."])
    try:
        with transaction.atomic():
            founding_offer.lock_email(email)
            if User.objects.filter(username__iexact=email).exists():
                raise taken
            user.save()
            founding_offer.take_waiting_card(user)
            PendingSignUp.objects.filter(email=email).delete()
    except IntegrityError:  # Made at the same moment, by the emailed invite.
        raise taken from None
    return user
