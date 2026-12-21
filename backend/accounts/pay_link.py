"""The pay link (ticket #1989): one public page, /pay, where a shop adds its card for the
founding offer with only its email, whether it has an account or not.

An email with an account opens what that account's own offer box opens (card, pay or retry
page). An email with no account opens the same page for the email: what it keeps waits for
the account made later with that email (founding_offer.take_waiting_card). Back from Stripe,
the done page keeps what the page saved and, while no account has the email, makes it with
one password.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import quote

from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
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
PAID_LINE = "Your payment went through. You have {ads} video ads for your first month."


def _waiting_payer(email: str) -> Payer:
    return Payer(None, email)


def box_for(email: str) -> tuple[Payer, dict[str, Any] | None]:
    """Who pays for `email`, and the box it is offered: its account's own box, or for an
    email with no account the box a new account gets (retry after a failed charge of its
    waiting card, none while one waits)."""
    account = founding_offer.account_with(email)
    if account is not None:
        return Payer.of(account), founding_offer.offer_for(account)
    payer = _waiting_payer(email)
    return payer, founding_offer._offer(list(payer.cards()))


def new_account_box() -> dict[str, Any] | None:
    """The box a new account sees now: card before launch, pay after."""
    return founding_offer._offer([])


def open_for(email: str, site: str) -> str | None:
    """Opens the Stripe page `email` is offered and answers where to send the browser, or
    None when it is offered nothing (a card on file or paid, staff, or a card waiting)."""
    payer, box = box_for(email)
    if box is None:
        return None
    token = new_token()
    base = site.rstrip("/")
    back = Return(f"{base}/pay?done={token}", f"{base}/pay?email={quote(email)}", token)
    if box["kind"] == "card":
        return founding_offer._open_card(payer, None, back)
    return founding_offer._open_pay(payer, box["kind"], None, back)


@dataclass(frozen=True)
class Done:
    """What the done page shows. `state`: "account" (the email has an account: Open
    AdForge), "make_account" (no account yet: choose a password), "later" (no account,
    too late to make it here: the emailed link or sign-up) or "not_finished" (back to the
    pay page)."""

    state: str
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
    if card is None or card.failed_at is not None:
        return None
    return card


def done(token: str) -> Done | None:
    """The done page for a pay link page, or None when the token names none."""
    page = _page(token)
    if page is None:
        return None
    card = _kept_card(page)
    if card is None:
        return Done("not_finished", page.email)
    if founding_offer.account_with(page.email) is not None:
        return Done("account", page.email, _line(card))
    if timezone.now() - page.opened_at > MAKE_ACCOUNT_WITHIN:
        return Done("later", page.email, _line(card))
    return Done("make_account", page.email, _line(card))


class Refused(Exception):
    """The done page can't make the account; says why in a plain sentence."""

    def __init__(self, field: str, messages: list[str]) -> None:
        super().__init__(" ".join(messages))
        self.field = field
        self.messages = messages


def make_account(token: str, password: str) -> User:
    """Makes the account for the done page's email, with this password, and gives it the
    card waiting for it. Only for a finished page opened within MAKE_ACCOUNT_WITHIN, and
    only while no account has the email."""
    page = _page(token)
    if page is None or timezone.now() - page.opened_at > MAKE_ACCOUNT_WITHIN:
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
    with transaction.atomic():
        founding_offer.lock_email(email)
        if User.objects.filter(username__iexact=email).exists():
            raise Refused("detail", ["That email already has an account. Sign in instead."])
        user.save()
        founding_offer.take_waiting_card(user)
        PendingSignUp.objects.filter(email=email).delete()
    return user
