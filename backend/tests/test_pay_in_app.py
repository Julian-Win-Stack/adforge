"""A shop pays $20 in the app (spec #1544, ticket #1548): after launch from the stop box, or
after a failed launch-day charge. Stripe is faked at accounts/payments.py; no test calls it."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.db.models import F
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import ad_limit, founding_offer, payments
from accounts.models import Card, OfferSettings, TermsVersion
from chat.models import Session

from .conftest import shop_owner, signed_in_client
from .test_card_on_file import (
    _card_on_file,
    _chat,
    _limit,
    _shop,
    _use,
    _webhook,
)
from .test_charge_the_cards import CHARGE, ChargingStripe

pytestmark = [pytest.mark.usefixtures("three_free_ads"), pytest.mark.django_db(transaction=True)]

MONTH = timedelta(days=30)


@dataclass
class FakeStripeWithPay(ChargingStripe):
    """Stripe's card pages, its launch-day charges, and its pay pages that a test pays or
    leaves."""

    pay_pages: dict[str, dict[str, Any]] = field(default_factory=dict)
    closed: list[str] = field(default_factory=list)

    def open_pay_page(
        self,
        *,
        email: str,
        customer_id: str | None,
        amount_dollars: int,
        success_url: str,
        cancel_url: str,
    ) -> payments.Page:
        if self.open_fails:
            raise payments.StripeFailed("Stripe is down")
        if customer_id is None:
            self.customers += 1
            customer_id = f"cus_{self.customers}"
        page_id = f"cs_pay_{len(self.pay_pages) + 1}"
        self.pay_pages[page_id] = {
            "email": email,
            "customer": customer_id,
            "amount": amount_dollars,
            "success_url": success_url,
            "cancel_url": cancel_url,
            "paid": False,
        }
        return payments.Page(
            id=page_id, url=f"https://stripe.test/{page_id}", customer_id=customer_id
        )

    def pay(self, page_id: str) -> None:
        self.pay_pages[page_id]["paid"] = True

    def close_page(self, page_id: str) -> None:
        if self.pay_pages[page_id]["paid"]:
            raise payments.StripeFailed("This Checkout Session is already complete.")
        self.closed.append(page_id)

    def payment(self, page_id: str) -> payments.Payment | None:
        page = self.pay_pages.get(page_id)
        if page is None or not page["paid"]:
            return None
        return payments.Payment(customer_id=page["customer"], payment_id=f"pi_{page_id}")


@pytest.fixture
def stripe(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStripeWithPay]:
    fake = FakeStripeWithPay()
    for name in (
        "open_card_page",
        "saved_card",
        "remove_card",
        "finished_page",
        "open_pay_page",
        "payment",
        "close_page",
        "charge_saved_card",
        "paid_charge",
    ):
        monkeypatch.setattr(payments, name, getattr(fake, name))
    yield fake


@pytest.fixture
def offer_on(settings: Settings, stripe: FakeStripeWithPay) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=90)).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"
    settings.STRIPE_WEBHOOK_SECRET = "whsec_fake"


@pytest.fixture
def staff() -> User:
    return User.objects.create_user(
        "julian@adforge.test", "julian@adforge.test", "pw", is_staff=True
    )


def _launch() -> None:
    OfferSettings.objects.filter(pk=founding_offer.current().pk).update(launched_at=timezone.now())


def _start_pay(api: APIClient, chat: Any) -> Any:
    return api.post("/api/auth/pay/", {"session": str(chat.pk)}, format="json")


def _pay(api: APIClient, stripe: FakeStripeWithPay, chat: Any) -> str:
    """Taps Pay, pays on the Stripe page, lands back in the chat."""
    started = _start_pay(api, chat)
    assert started.status_code == 201, started.content
    page_id: str = started.json()["url"].rsplit("/", 1)[1]
    stripe.pay(page_id)
    back = api.post("/api/auth/card/check/", {"session": str(chat.pk)}, format="json")
    assert back.status_code == 200, back.content
    return page_id


@pytest.mark.usefixtures("offer_on")
def test_before_launch_nobody_is_offered_pay_and_the_pay_page_is_refused(
    stripe: FakeStripeWithPay,
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)

    assert _limit(api, chat)["offer"]["kind"] == "card"
    assert _start_pay(api, chat).status_code == 409
    assert stripe.pay_pages == {}


@pytest.mark.usefixtures("offer_on")
def test_after_launch_paying_starts_the_paid_month_once_with_one_receipt(
    stripe: FakeStripeWithPay, staff: User
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    assert _limit(api, chat)["offer"]["kind"] == "pay"
    mail.outbox.clear()

    page_id = _pay(api, stripe, chat)
    # Stripe's own call comes after the return check: nothing new happens.
    assert _webhook(page_id).status_code == 200
    assert _webhook(page_id).status_code == 200

    page = stripe.pay_pages[page_id]
    assert page["amount"] == 20
    assert page["email"] == "owner@shop.test"
    assert page["success_url"].endswith(f"/chats/{chat.pk}?card=paid")
    assert page["cancel_url"].endswith(f"/chats/{chat.pk}")
    card = Card.objects.get(user=owner)
    assert card.paid_at is not None
    assert card.payment_id == f"pi_{page_id}"
    assert (card.price, card.ads_a_month) == (20, 30)
    assert card.terms_version == founding_offer.current_terms()
    limit = _limit(api, chat)
    assert limit["month"]["kind"] == "paid"
    assert (limit["month"]["left"], limit["month"]["of"]) == (30, 30)
    assert limit["left"] == 30
    assert limit["offer"] is None
    receipts = [one for one in mail.outbox if one.to == ["owner@shop.test"]]
    assert len(receipts) == 1
    assert receipts[0].subject == "Your AdForge receipt"
    rows = {row["email"]: row for row in signed_in_client(staff).get("/api/auth/people/").json()}
    assert rows["owner@shop.test"]["card"]["state"] == "paid"
    totals = signed_in_client(staff).get("/api/auth/people/cards/").json()
    assert (totals["taken"], totals["paid"], totals["paid_usd"]) == (1, 1, 20)
    # Paid here is never a month before launch: the money stop grows by one month only.
    assert founding_offer.ads_begun(owner) == 30


@pytest.mark.usefixtures("offer_on")
def test_the_webhook_first_then_the_return_check_record_one_payment(
    stripe: FakeStripeWithPay,
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    started = _start_pay(api, chat)
    page_id = started.json()["url"].rsplit("/", 1)[1]
    stripe.pay(page_id)
    mail.outbox.clear()

    assert _webhook(page_id).status_code == 200
    back = api.post("/api/auth/card/check/", {"session": str(chat.pk)}, format="json")

    assert back.json()["ad_limit"]["month"]["kind"] == "paid"
    assert Card.objects.filter(user=owner).count() == 1
    assert len([one for one in mail.outbox if one.to == ["owner@shop.test"]]) == 1


@pytest.mark.usefixtures("offer_on")
def test_leaving_the_pay_page_without_paying_changes_nothing(stripe: FakeStripeWithPay) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    started = _start_pay(api, chat)
    page_id = started.json()["url"].rsplit("/", 1)[1]

    back = api.post("/api/auth/card/check/", {"session": str(chat.pk)}, format="json")
    _webhook(page_id)

    assert back.json()["saved_line"] is None
    assert Card.objects.count() == 0
    assert _limit(api, chat)["offer"]["kind"] == "pay"


@pytest.mark.usefixtures("offer_on")
def test_with_more_payers_than_spots_after_launch_a_new_shop_can_still_pay(
    stripe: FakeStripeWithPay,
) -> None:
    offer = founding_offer.current()
    offer.spots = 1
    offer.save()
    _card_on_file(_shop(1), paid_at=timezone.now(), payment_id="pi_1")
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()

    assert _limit(api, chat)["offer"]["kind"] == "pay"
    assert _start_pay(api, chat).status_code == 201
    assert len(stripe.pay_pages) == 1


@pytest.mark.usefixtures("offer_on")
def test_the_price_paid_is_the_one_shown_when_pay_was_tapped(stripe: FakeStripeWithPay) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    started = _start_pay(api, chat)
    page_id = started.json()["url"].rsplit("/", 1)[1]
    terms_then = founding_offer.current_terms()
    founding_offer.save({"price": 25, "ads_a_month": 40, "terms": "New terms."}, owner)
    stripe.pay(page_id)

    _webhook(page_id)

    card = Card.objects.get(user=owner)
    assert (card.price, card.ads_a_month, card.terms_version) == (20, 30, terms_then)
    assert TermsVersion.objects.count() == 2


@pytest.mark.usefixtures("offer_on")
def test_a_failed_charge_pays_its_agreed_price_and_is_no_longer_failed(
    stripe: FakeStripeWithPay, staff: User
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    failed = _card_on_file(owner, failed_at=timezone.now(), failed_reason="Card declined")
    offer = founding_offer.current()
    offer.price = 35
    offer.save()
    assert _limit(api, chat)["offer"]["kind"] == "retry"
    mail.outbox.clear()

    page_id = _pay(api, stripe, chat)
    _webhook(page_id)

    assert stripe.pay_pages[page_id]["amount"] == 20
    assert stripe.pay_pages[page_id]["customer"] == failed.stripe_customer_id
    card = Card.objects.get(user=owner)
    assert card.pk == failed.pk
    assert card.failed_at is None
    assert card.paid_at is not None
    assert card.payment_id == f"pi_{page_id}"
    limit = _limit(api, chat)
    assert limit["month"]["kind"] == "paid"
    assert limit["offer"] is None
    assert len([one for one in mail.outbox if one.to == ["owner@shop.test"]]) == 1
    rows = {row["email"]: row for row in signed_in_client(staff).get("/api/auth/people/").json()}
    assert rows["owner@shop.test"]["card"]["state"] == "paid"


@pytest.mark.usefixtures("offer_on")
def test_accounts_that_paid_here_are_never_charged_by_charge_the_cards(
    stripe: FakeStripeWithPay, staff: User
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    _pay(api, stripe, chat)
    failed_shop = _shop(2)
    _card_on_file(failed_shop, failed_at=timezone.now(), failed_reason="Card declined")
    failed_api, failed_chat = signed_in_client(failed_shop), _chat(failed_shop)
    _pay(failed_api, stripe, failed_chat)
    on_file = _card_on_file(_shop(1))

    pressed = signed_in_client(staff).post(CHARGE)

    assert pressed.status_code < 300, pressed.content
    assert [made["card"] for made in stripe.charges] == [on_file.payment_method_id]


@pytest.mark.usefixtures("offer_on")
def test_after_the_paid_month_the_account_sees_ask_for_more_ads(
    stripe: FakeStripeWithPay,
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    _pay(api, stripe, chat)
    Card.objects.filter(user=owner).update(paid_at=F("paid_at") - MONTH)

    limit = _limit(api, chat)

    assert limit["month"] is None
    assert limit["offer"] is None
    assert limit["left"] == 0
    assert _start_pay(api, chat).status_code == 409


@pytest.mark.usefixtures("offer_on")
def test_a_pay_page_stripe_cannot_open_says_try_again(stripe: FakeStripeWithPay) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    stripe.open_fails = True

    refused = _start_pay(api, chat)

    assert refused.status_code == 503
    assert "Try again" in refused.json()["detail"]
    limit = ad_limit.state(chat)
    assert limit is not None and limit.left == 0


def test_with_no_stripe_key_the_pay_endpoint_is_not_there(stripe: FakeStripeWithPay) -> None:
    api, chat = signed_in_client(), _chat()

    assert _start_pay(api, chat).status_code == 404


def _page_id(started: Any) -> str:
    page_id: str = started.json()["url"].rsplit("/", 1)[1]
    return page_id


@pytest.mark.usefixtures("offer_on")
def test_paying_closes_the_other_open_pay_pages_and_a_second_payment_tells_staff(
    stripe: FakeStripeWithPay, staff: User
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _launch()
    first, second, third = (_page_id(_start_pay(api, chat)) for _ in range(3))
    stripe.pay(first)
    stripe.pay(second)
    mail.outbox.clear()

    _webhook(first)

    # The unpaid page can't take a payment any more; the paid one is past closing.
    assert stripe.closed == [third]
    _webhook(second)
    _webhook(second)

    card = Card.objects.get(user=owner)
    assert card.payment_id == f"pi_{first}"
    assert len([one for one in mail.outbox if one.to == ["owner@shop.test"]]) == 1
    to_staff = [one for one in mail.outbox if one.to == ["julian@adforge.test"]]
    assert len(to_staff) == 1
    assert to_staff[0].subject == "owner@shop.test paid twice"
    assert f"pi_{second}" in to_staff[0].body


def _card_page_then_launch_then_pay_page(api: APIClient, chat: Any) -> tuple[str, str]:
    """A card page opened before launch, the price changed after launch, then Pay tapped."""
    card_page = _page_id(api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json"))
    _launch()
    founding_offer.save({"price": 25, "ads_a_month": 40, "terms": "New terms."}, shop_owner())
    return card_page, _page_id(_start_pay(api, chat))


@pytest.mark.usefixtures("offer_on")
def test_a_card_charged_at_once_after_launch_closes_the_open_pay_page(
    stripe: FakeStripeWithPay,
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    card_page, pay_page = _card_page_then_launch_then_pay_page(api, chat)
    stripe.finish(card_page)

    _webhook(card_page)

    card = Card.objects.get(user=shop_owner())
    assert card.paid_at is not None
    assert (card.price, card.ads_a_month) == (20, 30)
    assert stripe.closed == [pay_page]


@pytest.mark.usefixtures("offer_on")
def test_a_card_not_yet_charged_takes_the_price_its_pay_page_took(
    stripe: FakeStripeWithPay,
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    card_page, pay_page = _card_page_then_launch_then_pay_page(api, chat)
    stripe.finish(card_page)
    # Stripe can't be reached for the charge made at once: the card stays unpaid for now.
    stripe.unreachable.add(f"pm_{card_page}")
    _webhook(card_page)
    stripe.pay(pay_page)

    _webhook(pay_page)

    card = Card.objects.get(user=shop_owner())
    assert card.payment_id == f"pi_{pay_page}"
    assert (card.price, card.ads_a_month) == (25, 40)
    assert card.terms_version == founding_offer.current_terms()
    assert stripe.pay_pages[pay_page]["amount"] == 25


@pytest.mark.usefixtures("offer_on")
def test_a_pay_page_opened_with_no_chat_comes_back_to_the_start_page(
    stripe: FakeStripeWithPay,
) -> None:
    api = signed_in_client()
    _launch()

    started = api.post("/api/auth/pay/", {}, format="json")

    assert started.status_code == 201, started.content
    page_id = _page_id(started)
    assert stripe.pay_pages[page_id]["success_url"] == "http://testserver/?card=paid"
    assert stripe.pay_pages[page_id]["cancel_url"] == "http://testserver/"
    stripe.pay(page_id)
    back = api.post("/api/auth/card/check/", {}, format="json")
    assert back.json()["ad_limit"]["month"]["kind"] == "paid"


@pytest.mark.usefixtures("offer_on")
def test_a_pay_page_for_someone_elses_chat_is_still_not_found(stripe: FakeStripeWithPay) -> None:
    theirs = Session.objects.create(
        owner=User.objects.create_user("shop1@shop.test", "shop1@shop.test", "pw")
    )
    _launch()

    refused = signed_in_client().post("/api/auth/pay/", {"session": str(theirs.pk)}, format="json")

    assert refused.status_code == 404
    assert stripe.pay_pages == {}
