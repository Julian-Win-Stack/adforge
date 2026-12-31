"""The one place that talks to Stripe (spec #1544). Every other module, and every test, goes
through these functions; tests replace them with a fake, so no test ever calls Stripe.

Cards are saved with Stripe Checkout in setup mode: Stripe checks the card and keeps it on a
Stripe Customer for a later charge without the shop present; nothing is charged. After launch
a shop pays on a Checkout page in payment mode instead. Amounts are US dollars.
"""

from dataclasses import dataclass

import stripe
from django.conf import settings
from stripe.params import PaymentIntentCreateParams
from stripe.params.checkout import SessionCreateParams


class StripeFailed(Exception):
    """Stripe refused the call or couldn't be reached."""


class BadSignature(Exception):
    """A webhook call that Stripe didn't sign with our webhook secret."""


@dataclass(frozen=True)
class Page:
    """A Stripe page opened for a shop: where to send its browser."""

    id: str
    url: str
    customer_id: str


@dataclass(frozen=True)
class SavedCard:
    """A card a finished card page saved."""

    customer_id: str
    payment_method_id: str
    brand: str
    last4: str


def _client() -> stripe.StripeClient:
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def _open_page(email: str, customer_id: str | None, params: SessionCreateParams) -> Page:
    """Opens a Checkout page with `params` for a new Stripe Customer for `email`, unless
    `customer_id` names its one already."""
    client = _client()
    try:
        if customer_id is None:
            customer_id = client.v1.customers.create(params={"email": email}).id
        page = client.v1.checkout.sessions.create(params={**params, "customer": customer_id})
    except stripe.StripeError as failed:
        raise StripeFailed(str(failed)) from failed
    if not page.url:
        raise StripeFailed("Stripe gave no page address.")
    return Page(id=page.id, url=page.url, customer_id=customer_id)


def open_card_page(
    *, email: str, customer_id: str | None, success_url: str, cancel_url: str
) -> Page:
    """A Stripe card page for the account: a new Stripe Customer for `email` unless
    `customer_id` names its one already. `success_url` may hold {CHECKOUT_SESSION_ID}."""
    return _open_page(
        email,
        customer_id,
        {
            "mode": "setup",
            # Cards only: a charge on launch day needs a card, with its brand and last 4.
            "allowed_payment_method_types": ["card"],
            # Saved for a later charge made without the shop on the page.
            "setup_intent_data": {"metadata": {"for": "founding offer"}},
            "success_url": success_url,
            "cancel_url": cancel_url,
        },
    )


def saved_card(page_id: str) -> SavedCard | None:
    """The card the page saved, or None while it isn't finished (or was left)."""
    try:
        page = _client().v1.checkout.sessions.retrieve(
            page_id, params={"expand": ["setup_intent.payment_method"]}
        )
    except stripe.StripeError as failed:
        raise StripeFailed(str(failed)) from failed
    intent = page.setup_intent
    if page.status != "complete" or not isinstance(intent, stripe.SetupIntent):
        return None
    method = intent.payment_method
    if not isinstance(method, stripe.PaymentMethod):
        return None
    card = method.card
    found = page.customer
    customer = found.id if isinstance(found, stripe.Customer) else found
    if not customer:
        return None
    return SavedCard(
        customer_id=customer,
        payment_method_id=method.id,
        brand=card.brand if card else "",
        last4=card.last4 if card else "",
    )


@dataclass(frozen=True)
class Payment:
    """A payment a finished pay page took."""

    customer_id: str
    payment_id: str


def open_pay_page(
    *,
    email: str,
    customer_id: str | None,
    amount_dollars: int,
    success_url: str,
    cancel_url: str,
) -> Page:
    """A Stripe pay page for the account: one payment of `amount_dollars` US dollars, for a
    new Stripe Customer for `email` unless `customer_id` names its one already."""
    return _open_page(
        email,
        customer_id,
        {
            "mode": "payment",
            "allowed_payment_method_types": ["card"],
            "line_items": [
                {
                    "quantity": 1,
                    "price_data": {
                        "currency": "usd",
                        "unit_amount": amount_dollars * 100,
                        "product_data": {"name": "AdForge, one month"},
                    },
                }
            ],
            "payment_intent_data": {"metadata": {"for": "founding offer"}},
            "success_url": success_url,
            "cancel_url": cancel_url,
        },
    )


def close_page(page_id: str) -> None:
    """Expires an open Checkout page, so it can no longer take a payment. Raises
    StripeFailed when Stripe refuses, as it does for a page already finished."""
    try:
        _client().v1.checkout.sessions.expire(page_id)
    except stripe.StripeError as failed:
        raise StripeFailed(str(failed)) from failed


def payment(page_id: str) -> Payment | None:
    """The payment a pay page took, or None while it isn't paid (or was left)."""
    try:
        page = _client().v1.checkout.sessions.retrieve(page_id)
    except stripe.StripeError as failed:
        raise StripeFailed(str(failed)) from failed
    if page.status != "complete" or page.payment_status != "paid":
        return None
    found, intent = page.customer, page.payment_intent
    customer = found.id if isinstance(found, stripe.Customer) else found
    payment_id = intent.id if isinstance(intent, stripe.PaymentIntent) else intent
    if not customer or not payment_id:
        return None
    return Payment(customer_id=customer, payment_id=payment_id)


def remove_card(payment_method_id: str) -> None:
    """Detaches the card from its Stripe Customer: it can never be charged again."""
    try:
        _client().v1.payment_methods.detach(payment_method_id)
    except stripe.StripeError as failed:
        raise StripeFailed(str(failed)) from failed


def finished_page(payload: bytes, signature: str) -> str | None:
    """The id of the Checkout page a signed Stripe webhook call says finished, or None for
    any other event. Raises BadSignature when the call isn't Stripe's."""
    try:
        event = _client().construct_event(payload, signature, settings.STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.SignatureVerificationError) as bad:
        raise BadSignature from bad
    if event.type != "checkout.session.completed":
        return None
    page_id = getattr(event.data.object, "id", None)
    return page_id if isinstance(page_id, str) else None


@dataclass(frozen=True)
class Charge:
    """What a charge of a saved card came to: paid, or not and Stripe's reason."""

    paid: bool
    payment_id: str
    reason: str = ""


def charge_saved_card(
    *,
    customer_id: str,
    payment_method_id: str,
    dollars: int,
    idempotency_key: str,
    card_ref: str,
) -> Charge:
    """Charges the saved card `dollars` once, with the shop not on the page (off-session).
    Stripe answers the same charge to the same `idempotency_key`, so a retry never charges
    twice. A charge the bank declines, or that needs the cardholder to confirm it (Stripe's
    authentication_required), is an unpaid Charge with Stripe's reason, and so is a card
    Stripe can no longer charge (taken off, or its Customer deleted). `card_ref` is kept on
    the charge so paid_charge can find it. Raises StripeFailed when Stripe can't be reached,
    is busy or errs, so the card can be tried again."""
    params: PaymentIntentCreateParams = {
        "amount": dollars * 100,
        "currency": "usd",
        "customer": customer_id,
        "payment_method": payment_method_id,
        "off_session": True,
        "confirm": True,
        "description": "AdForge founding offer: one month",
        "metadata": {"for": "founding offer", "card": card_ref},
    }
    try:
        intent = _client().v1.payment_intents.create(
            params=params, options={"idempotency_key": idempotency_key}
        )
    except stripe.CardError as declined:
        found = declined.error.payment_intent if declined.error else None
        reason = declined.user_message or str(declined) or "The card was declined."
        if declined.code == "authentication_required":
            reason = f"The bank asked the cardholder to confirm the charge. {reason}"
        return Charge(paid=False, payment_id=found.id if found else "", reason=reason)
    except stripe.InvalidRequestError as refused:
        found = refused.error.payment_intent if refused.error else None
        reason = refused.user_message or str(refused) or "Stripe refused the charge."
        return Charge(paid=False, payment_id=found.id if found else "", reason=reason)
    except stripe.StripeError as failed:
        raise StripeFailed(str(failed)) from failed
    if intent.status == "succeeded":
        return Charge(paid=True, payment_id=intent.id)
    return Charge(
        paid=False, payment_id=intent.id, reason=f"Stripe left the charge {intent.status}."
    )


@dataclass(frozen=True)
class PaidCharge:
    """A charge Stripe already made, and the whole dollars it took."""

    payment_id: str
    dollars: int


def paid_charge(*, customer_id: str, card_ref: str) -> PaidCharge | None:
    """A charge that already succeeded for `card_ref` on the Customer, or None.
    Asked before every charge: a charge Stripe made whose answer never reached the app
    (a timeout, a worker that died) is found here and never made twice, also after Stripe
    has forgotten its idempotency key (24 hours). Listing is used, not Stripe's search,
    because a list shows a charge at once."""
    try:
        intents = _client().v1.payment_intents.list(params={"customer": customer_id, "limit": 100})
    except stripe.StripeError as failed:
        raise StripeFailed(str(failed)) from failed
    for intent in intents.auto_paging_iter():
        metadata = intent.metadata.to_dict() if intent.metadata else {}
        if metadata.get("card") == card_ref and intent.status == "succeeded":
            return PaidCharge(intent.id, intent.amount // 100)
    return None
