"""A price of its own for one shop, set by staff on People: what its box says, what the card it
adds is charged, and what happens to a card or a Stripe page from before the price was set.
Stripe is faked at accounts/payments.py; no test calls it."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from urllib.parse import unquote

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import founding_offer, pay_link, payments
from accounts.models import Card, CardPage, OfferSettings, ShopPrice
from outreach.models import ShopLink

from .conftest import signed_in_client
from .test_pay_in_app import FakeStripeWithPay

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("offer_on")]

PAY = "/api/auth/pay-link/"
SITE = "https://app.example.test"


@pytest.fixture
def stripe(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStripeWithPay]:
    fake = FakeStripeWithPay()
    for name in (
        "open_card_page",
        "saved_card",
        "remove_card",
        "open_pay_page",
        "payment",
        "close_page",
        "charge_saved_card",
        "paid_charge",
    ):
        monkeypatch.setattr(payments, name, getattr(fake, name))
    cache.clear()  # The pay link counts tries in the cache, which outlives a test.
    yield fake


@pytest.fixture
def offer_on(settings: Settings, stripe: FakeStripeWithPay) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=90)).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"
    settings.PUBLIC_APP_URL = SITE


@pytest.fixture
def shop() -> User:
    return User.objects.create_user("shop@shop.test", "shop@shop.test", "pw")


@pytest.fixture
def staff() -> APIClient:
    return signed_in_client(User.objects.create_user("j@adforge.test", "", "pw", is_staff=True))


def _set(staff: APIClient, shop: User, price: Any) -> Any:
    return staff.post(f"/api/auth/people/{shop.pk}/price/", {"price": price}, format="json")


def _launch() -> None:
    founding_offer.current()
    OfferSettings.objects.update(launched_at=timezone.now())


def _said(box: dict[str, Any] | None) -> str:
    assert box is not None
    return " ".join([*box["lines"], box["button"], box["button_note"], box["small_print"]])


def _open_card_page(shop: User) -> str:
    return founding_offer.open_card_page(shop, None, SITE).rsplit("/", 1)[1]


def _keep_card(stripe: FakeStripeWithPay, page_id: str) -> Card:
    stripe.finish(page_id)
    card = founding_offer.record(page_id)
    assert card is not None
    return card


def _add_card(stripe: FakeStripeWithPay, shop: User) -> Card:
    return _keep_card(stripe, _open_card_page(shop))


def test_a_shop_with_its_own_price_reads_it_and_its_card_is_charged_it(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User
) -> None:
    other = User.objects.create_user("other@shop.test", "other@shop.test", "pw")

    row = _set(staff, shop, 10).json()

    assert (row["price"], row["own_price"], row["normal_price"]) == (10, 10, 20)
    said = _said(founding_offer.offer_for(shop))
    assert "$10" in said and "$20" not in said
    card = _add_card(stripe, shop)
    assert card.page is not None and card.page.price == 10
    charged = founding_offer.charge(card.pk)
    assert charged is not None and (charged.outcome, charged.dollars) == ("paid", 10)

    assert "$20" in _said(founding_offer.offer_for(other))
    assert _add_card(stripe, other).price == 20


def test_after_launch_the_shop_pays_its_own_price(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User
) -> None:
    _launch()
    _set(staff, shop, 10)

    assert founding_offer.offer_for(shop)["button"] == "Pay $10"  # type: ignore[index]
    founding_offer.open_pay_page(shop, None, SITE)
    assert CardPage.objects.get().price == 10


def test_a_card_page_open_when_the_price_goes_back_saves_everyones_price(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User
) -> None:
    _set(staff, shop, 10)
    page_id = _open_card_page(shop)
    _set(staff, shop, None)
    assert _keep_card(stripe, page_id).price == 20


@pytest.mark.parametrize("price", [10, 35])
def test_a_card_page_opened_before_the_price_was_set_saves_the_new_price(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User, price: int
) -> None:
    page_id = _open_card_page(shop)
    _set(staff, shop, price)
    assert _keep_card(stripe, page_id).price == price


@pytest.mark.parametrize("prices", [[10], [35], [10, 35], [10, None]])
def test_a_saved_card_follows_the_price_up_and_down(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User, prices: list[int | None]
) -> None:
    card = _add_card(stripe, shop)
    for price in prices:
        row = _set(staff, shop, price).json()
    charged = founding_offer.charge(card.pk)
    assert charged is not None
    assert charged.dollars == row["price"] == (prices[-1] or 20)
    assert row["own_price"] == prices[-1]


def test_a_card_waiting_for_the_shops_email_follows_the_price_too(
    staff: APIClient, shop: User
) -> None:
    waiting = Card.objects.create(
        email=shop.email,
        stripe_customer_id="cus_1",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
    )
    _set(staff, shop, 10)
    waiting.refresh_from_db()
    assert waiting.price == 10


def test_a_removed_card_keeps_the_price_the_shop_agreed_to(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User
) -> None:
    card = _add_card(stripe, shop)
    Card.objects.filter(pk=card.pk).update(removed_at=timezone.now())
    _set(staff, shop, 10)
    card.refresh_from_db()
    assert card.price == 20


def test_a_failed_card_is_asked_for_the_new_price(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User
) -> None:
    card = _add_card(stripe, shop)
    Card.objects.filter(pk=card.pk).update(failed_at=timezone.now())
    _set(staff, shop, 10)
    assert founding_offer.offer_for(shop)["button"] == "Pay $10"  # type: ignore[index]


def test_a_shop_that_paid_keeps_the_price_it_paid(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User
) -> None:
    card = _add_card(stripe, shop)
    Card.objects.filter(pk=card.pk).update(paid_at=timezone.now())

    refused = _set(staff, shop, 10)

    assert refused.status_code == 409
    card.refresh_from_db()
    assert card.price == 20
    assert founding_offer.own_price(shop) is None


def test_a_pay_page_open_at_the_old_price_is_closed(
    stripe: FakeStripeWithPay,
    staff: APIClient,
    shop: User,
    django_capture_on_commit_callbacks: Any,
) -> None:
    _launch()
    page_id = founding_offer.open_pay_page(shop, None, SITE).rsplit("/", 1)[1]
    with django_capture_on_commit_callbacks(execute=True):
        _set(staff, shop, 10)
    assert stripe.closed == [page_id]


def test_the_pay_link_filled_with_the_shops_email_shows_its_price(
    staff: APIClient, shop: User
) -> None:
    _set(staff, shop, 10)
    anyone = APIClient()
    assert "$10" in _said(anyone.get(PAY, {"email": "Shop@shop.test"}).json()["box"])
    assert "$20" in _said(anyone.get(PAY, {"email": "new@shop.test"}).json()["box"])
    assert "$20" in _said(anyone.get(PAY).json()["box"])


def test_an_email_typed_on_a_shops_own_link_is_offered_its_accounts_price(
    staff: APIClient, shop: User
) -> None:
    shop.set_unusable_password()
    shop.save()
    ShopLink.objects.create(shop_name="Shop", email=shop.email, email_typed=True, account=shop)
    _set(staff, shop, 10)
    payer, box = pay_link.box_for(shop.email)
    assert payer.user is None
    assert "$10" in _said(box)


def test_a_pay_link_with_a_broken_email_shows_everyones_box() -> None:
    assert "$20" in _said(APIClient().get(PAY, {"email": "a\x00b"}).json()["box"])


def test_the_terms_opened_signed_out_from_a_box_say_the_boxs_price(
    staff: APIClient, shop: User
) -> None:
    _set(staff, shop, 35)
    anyone = APIClient()
    link = anyone.get(PAY, {"email": shop.email}).json()["box"]["terms_url"]
    query = link.split("?", 1)[1]
    assert shop.email not in unquote(link)
    said = anyone.get(f"/api/auth/terms/?{query}").json()["text"]
    assert "a single payment of $35 " in said
    # A price nobody signed is not said.
    forged = anyone.get("/api/auth/terms/", {"price": "1:forged"}).json()["text"]
    assert "a single payment of $20 " in forged


def test_a_retry_paid_at_the_old_price_is_recorded_at_what_stripe_took(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User
) -> None:
    card = _add_card(stripe, shop)
    Card.objects.filter(pk=card.pk).update(failed_at=timezone.now())
    page_id = founding_offer.open_pay_page(shop, None, SITE).rsplit("/", 1)[1]
    stripe.pay(page_id)
    _set(staff, shop, 10)
    kept = founding_offer.record(page_id)
    assert kept is not None and kept.paid_at is not None and kept.price == 20


def test_a_charge_whose_answer_was_lost_is_recorded_at_what_stripe_took(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User
) -> None:
    card = _add_card(stripe, shop)
    stripe.answer_lost.add(card.payment_method_id)
    lost = founding_offer.charge(card.pk)
    assert lost is not None and lost.outcome == "unreachable"
    _set(staff, shop, 10)
    charged = founding_offer.charge(card.pk)
    assert charged is not None and (charged.outcome, charged.dollars) == ("paid", 20)
    card.refresh_from_db()
    assert card.price == 20 and len(stripe.charges) == 1


@pytest.mark.parametrize("failed", [False, True])
def test_a_price_set_while_stripe_opens_the_pay_page_opens_one_at_the_new_price(
    stripe: FakeStripeWithPay,
    staff: APIClient,
    shop: User,
    monkeypatch: pytest.MonkeyPatch,
    failed: bool,
) -> None:
    if failed:
        card = _add_card(stripe, shop)
        Card.objects.filter(pk=card.pk).update(failed_at=timezone.now())
    else:
        _launch()

    def slowly(**asked: Any) -> payments.Page:
        page = stripe.open_pay_page(**asked)
        if len(stripe.pay_pages) == 1:
            _set(staff, shop, 10)
        return page

    monkeypatch.setattr(payments, "open_pay_page", slowly)
    page_id = founding_offer.open_pay_page(shop, None, SITE).rsplit("/", 1)[1]
    assert stripe.pay_pages[page_id]["amount"] == 10
    assert len(stripe.closed) == 1 and page_id not in stripe.closed


def test_a_price_set_while_stripe_opens_the_card_page_is_the_one_saved(
    stripe: FakeStripeWithPay, staff: APIClient, shop: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slowly(**asked: Any) -> payments.Page:
        _set(staff, shop, 10)
        return stripe.open_card_page(**asked)

    monkeypatch.setattr(payments, "open_card_page", slowly)
    assert _keep_card(stripe, _open_card_page(shop)).price == 10


def test_admin_cannot_change_a_price_past_the_people_page(staff: APIClient, shop: User) -> None:
    _set(staff, shop, 10)
    price = ShopPrice.objects.get()
    root = User.objects.create_superuser("root@adforge.test", "", "pw")
    admin = Client()
    admin.force_login(root)
    at = f"/admin/accounts/shopprice/{price.pk}"
    assert admin.post(f"{at}/delete/", {"post": "yes"}).status_code == 403
    assert admin.post(f"{at}/change/", {"price": 5}).status_code == 403
    assert admin.get("/admin/accounts/shopprice/add/").status_code == 403


def test_a_signed_in_shop_reads_its_price_in_the_terms(staff: APIClient, shop: User) -> None:
    _set(staff, shop, 10)
    agreed = "a single payment of $10 "
    assert agreed in signed_in_client(shop).get("/api/auth/terms/").json()["text"]
    assert agreed not in APIClient().get("/api/auth/terms/").json()["text"]


@pytest.mark.parametrize("price", [0, -5, "ten", 9.5, True, "", 1_000_001])
def test_a_price_that_is_not_whole_dollars_is_refused(
    staff: APIClient, shop: User, price: Any
) -> None:
    assert _set(staff, shop, price).status_code == 400
    assert founding_offer.own_price(shop) is None


def test_only_staff_set_a_price(shop: User) -> None:
    assert _set(signed_in_client(shop), shop, 1).status_code == 403
