"""The pay link's edges (ticket #1989), each called directly with no chat and no commit:
removed and failed waiting cards, a waiting card meeting an account that has one, staff's
remove answers, and the real owner of an address taking it back.
Stripe is faked at accounts/payments.py; no test calls it."""

from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import emails, founding_offer, pay_link, payments
from accounts.models import Card, CardPage

from .conftest import signed_in_client

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_tries_counted() -> None:
    # The sign-in limit counts tries in the cache, which outlives a test.
    cache.clear()


EMAIL = "new@shop.test"


@pytest.fixture
def offer_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=90)).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"


def _waiting(**more: Any) -> Card:
    return Card.objects.create(
        email=EMAIL,
        stripe_customer_id="cus_1",
        payment_method_id="pm_1",
        brand="visa",
        last4="4242",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
        **more,
    )


def _page(card: Card, token: str = "tok") -> CardPage:
    page = CardPage.objects.create(
        stripe_id="cs_1",
        email=EMAIL,
        done_token=token,
        stripe_customer_id="cus_1",
        terms_version=card.terms_version,
        price=20,
        ads_a_month=30,
        recorded_at=timezone.now(),
    )
    card.page = page
    card.save(update_fields=["page"])
    return page


@pytest.mark.usefixtures("offer_on")
def test_a_removed_waiting_card_makes_no_account_on_the_done_page() -> None:
    _page(_waiting(removed_at=timezone.now()))

    assert pay_link.done("tok", "tok") == pay_link.Done("not_finished", EMAIL)
    with pytest.raises(pay_link.Refused):
        pay_link.make_account("tok", "a long enough password 7", "tok")
    assert not User.objects.filter(username=EMAIL).exists()


@pytest.mark.usefixtures("offer_on")
def test_only_the_browser_that_tapped_can_make_the_account() -> None:
    _page(_waiting())

    elsewhere, here = pay_link.done("tok", None), pay_link.done("tok", "tok")
    assert elsewhere is not None and elsewhere.state == "later"
    assert here is not None and here.state == "make_account"
    with pytest.raises(pay_link.Refused):
        pay_link.make_account("tok", "a long enough password 7", "other")


def test_a_waiting_card_that_failed_before_its_account_gives_no_month() -> None:
    card = _waiting(failed_at=timezone.now() - timedelta(days=2))
    user = User.objects.create_user(EMAIL, EMAIL, "pw")

    founding_offer.take_waiting_card(user)

    card.refresh_from_db()
    assert card.user == user
    assert founding_offer.month(user) is None
    assert founding_offer.ads_begun(user) == 0


def test_an_account_with_a_card_leaves_a_live_waiting_card_waiting() -> None:
    user = User.objects.create_user(EMAIL, EMAIL, "pw")
    own = _waiting()
    own.user = user
    own.save(update_fields=["user"])
    waiting = _waiting()

    founding_offer.take_waiting_card(user)

    waiting.refresh_from_db()
    assert waiting.user is None
    assert founding_offer.waiting_cards()[0]["email"] == EMAIL


def test_staff_hear_when_a_waiting_card_was_not_removed_or_stripe_did_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff = User.objects.create_user("julian@adforge.test", "julian@adforge.test", "pw")
    staff.is_staff = True
    staff.save()
    api = signed_in_client(staff)
    remove = "/api/auth/people/waiting/remove/"

    nothing = api.post(remove, {"email": EMAIL}, format="json").json()
    assert "wasn't removed" in nothing["detail"]

    _waiting()

    def down(payment_method_id: str) -> None:
        raise payments.StripeFailed("Stripe is down")

    monkeypatch.setattr(payments, "remove_card", down)
    monkeypatch.setattr(payments, "paid_charge", lambda **_: None)
    answer = api.post(remove, {"email": EMAIL}, format="json").json()
    assert "Stripe didn't answer" in answer["detail"]
    assert Card.objects.get().removed_at is not None


def test_the_real_owner_resetting_the_password_signs_the_other_person_out() -> None:
    user = User.objects.create_user(EMAIL, EMAIL, "a long enough password 7")
    other = APIClient()
    other.force_login(user)
    assert other.get("/api/auth/me/").status_code == 200

    uid = urlsafe_base64_encode(force_bytes(user.pk))
    reset = f"/api/auth/password-reset/{uid}/{emails.password_links.make_token(user)}/"
    owner = APIClient()
    assert owner.post(reset, {"password": "the owner's own password 9"}).status_code == 200

    assert other.get("/api/auth/me/").status_code == 401
