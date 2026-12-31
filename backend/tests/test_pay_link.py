"""The pay link, /pay (ticket #1989): a shop adds its card with only its email, account or
not; a card for an email with no account waits and joins the account made with it.
Stripe is faked at accounts/payments.py; no test calls it."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import ad_limit, emails, founding_offer, pay_link, payments
from accounts.models import Card, CardPage, Invite, OfferSettings, PendingSignUp, SignUpLink
from outreach.models import ShopLink

from .conftest import signed_in_client
from .test_charge_the_cards import CHARGE
from .test_pay_in_app import FakeStripeWithPay

pytestmark = pytest.mark.django_db(transaction=True)

SITE = "https://app.example.test"
PAY = "/api/auth/pay-link/"
NEW = "new@shop.test"
PASSWORD = "a long enough password 7"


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
    settings.PUBLIC_APP_URL = SITE


@pytest.fixture
def staff() -> User:
    return User.objects.create_user(
        "julian@adforge.test", "julian@adforge.test", "pw", is_staff=True
    )


def _shop(email: str = "shop@shop.test") -> User:
    return User.objects.create_user(email, email, "pw")


def _launch() -> None:
    OfferSettings.objects.filter(pk=founding_offer.current().pk).update(launched_at=timezone.now())


# The browser a test's shop uses: it keeps the cookie the pay link sets, as a browser does.
_BROWSER: list[APIClient] = []


@pytest.fixture(autouse=True)
def browser() -> APIClient:
    # The pay link's and sign-in's limits count tries in the cache, which outlives a test.
    cache.clear()
    _BROWSER[:] = [APIClient()]
    return _BROWSER[0]


def _tap(email: str, api: APIClient | None = None) -> Any:
    return (api or _BROWSER[0]).post(PAY, {"email": email}, format="json")


def _page_id(answer: Any) -> str:
    assert answer.status_code == 201, answer.content
    page_id: str = answer.json()["url"].rsplit("/", 1)[1]
    return page_id


def _token(stripe: FakeStripeWithPay, page_id: str) -> str:
    pages = stripe.pay_pages if page_id.startswith("cs_pay") else stripe.pages
    url: str = pages[page_id]["success_url"]
    assert url.startswith(f"{SITE}/pay?done=")
    return url.split("done=", 1)[1]


def _finish(stripe: FakeStripeWithPay, page_id: str) -> None:
    if page_id.startswith("cs_pay"):
        stripe.pay(page_id)
    else:
        stripe.finish(page_id)


def _done(token: str, api: APIClient | None = None) -> Any:
    return (api or _BROWSER[0]).get(f"{PAY}done/{token}/")


def _make(token: str, api: APIClient | None = None, password: str = PASSWORD) -> Any:
    return (api or _BROWSER[0]).post(f"{PAY}done/{token}/", {"password": password}, format="json")


def _add_card_for(stripe: FakeStripeWithPay, email: str) -> str:
    """Types the email on /pay, finishes Stripe's page, lands on the done page: its token."""
    page_id = _page_id(_tap(email))
    _finish(stripe, page_id)
    token = _token(stripe, page_id)
    assert _done(token).status_code == 200
    return token


@pytest.mark.usefixtures("offer_on")
def test_signed_out_the_page_shows_the_new_account_box_and_signed_in_names_the_account() -> None:
    signed_out = APIClient().get(PAY).json()
    assert signed_out["open"] is True
    assert signed_out["account"] is None
    assert signed_out["box"]["kind"] == "card"
    assert signed_out["box"]["button"] == "Add your card"

    shop = _shop()
    mine = signed_in_client(shop).get(PAY).json()
    assert mine["account"] == "shop@shop.test"
    assert mine["box"]["kind"] == "card"
    # With an email in the link, the page is for that email, not the account signed in.
    assert signed_in_client(shop).get(PAY, {"email": NEW}).json()["account"] is None

    _launch()
    assert APIClient().get(PAY).json()["box"]["kind"] == "pay"


def test_with_the_offer_off_paying_is_not_open(stripe: FakeStripeWithPay) -> None:
    assert APIClient().get(PAY).status_code == 404
    assert _tap(NEW).status_code == 404
    assert APIClient().get(f"{PAY}done/anything/").status_code == 404
    assert stripe.pages == {}


@pytest.mark.usefixtures("offer_on")
def test_an_email_with_an_account_adds_the_accounts_own_card(stripe: FakeStripeWithPay) -> None:
    shop = _shop()

    page_id = _page_id(_tap("Shop@Shop.test"))

    page = stripe.pages[page_id]
    assert page["email"] == "shop@shop.test"
    assert page["cancel_url"] == f"{SITE}/pay?email=shop%40shop.test"
    stripe.finish(page_id)
    done = _done(_token(stripe, page_id)).json()
    assert done["state"] == "account"
    assert done["line"].startswith("Your card is saved.")
    card = Card.objects.get()
    assert card.user == shop
    assert founding_offer.month(shop) is not None


@pytest.mark.usefixtures("offer_on")
def test_a_signed_in_account_pays_with_no_email_typed(stripe: FakeStripeWithPay) -> None:
    shop = _shop()
    page_id = _page_id(signed_in_client(shop).post(PAY, {}, format="json"))
    assert stripe.pages[page_id]["email"] == "shop@shop.test"
    # Signed out, an email is needed.
    assert APIClient().post(PAY, {}, format="json").status_code == 400


@pytest.mark.usefixtures("offer_on")
def test_an_email_offered_nothing_gets_one_sentence_and_no_stripe_page(
    stripe: FakeStripeWithPay, staff: User
) -> None:
    has_card = _shop("card@shop.test")
    _add_card_for(stripe, "card@shop.test")
    _add_card_for(stripe, NEW)
    pages = len(stripe.pages)

    for email in ("card@shop.test", "julian@adforge.test", NEW):
        answer = _tap(email)
        assert answer.status_code == 200
        assert answer.json() == {"url": None, "detail": pay_link.NOTHING}
    assert len(stripe.pages) == pages
    assert founding_offer.month(has_card) is not None
    shown = signed_in_client(has_card).get(PAY).json()
    assert shown["box"] is None and shown["detail"] == pay_link.NOTHING


@pytest.mark.usefixtures("offer_on")
def test_an_email_with_no_account_keeps_a_waiting_card_and_is_emailed_to_make_it(
    stripe: FakeStripeWithPay, staff: User
) -> None:
    founding_offer.current()
    OfferSettings.objects.update(price=25, ads_a_month=40)

    _add_card_for(stripe, NEW)

    card = Card.objects.get()
    assert card.user is None and card.email == NEW
    assert (card.price, card.ads_a_month) == (25, 40)
    assert card.terms_version == founding_offer.current_terms()
    [made] = [sent for sent in mail.outbox if sent.to == [NEW]]
    assert made.subject == "Your card is saved: make your AdForge account"
    invite = Invite.objects.get(email=NEW)
    assert f"{SITE}/invite/{invite.token}" in made.body
    [staff_mail] = [sent for sent in mail.outbox if sent.to == ["julian@adforge.test"]]
    assert staff_mail.subject == f"{NEW} added a card (no account yet)"


@pytest.mark.usefixtures("offer_on")
def test_the_webhook_and_the_done_page_keep_the_card_once_in_either_order(
    stripe: FakeStripeWithPay,
) -> None:
    page_id = _page_id(_tap(NEW))
    stripe.finish(page_id)
    token = _token(stripe, page_id)

    founding_offer.record(page_id)
    assert _done(token).json()["state"] == "make_account"
    founding_offer.record(page_id)

    assert Card.objects.count() == 1
    assert len([sent for sent in mail.outbox if sent.to == [NEW]]) == 1


@pytest.mark.usefixtures("offer_on")
def test_the_done_page_makes_the_account_with_the_card_and_signs_in(
    stripe: FakeStripeWithPay,
) -> None:
    PendingSignUp.objects.create(email=NEW, password="x", link=SignUpLink.objects.create())
    page_id = _page_id(_tap(NEW))
    token = _token(stripe, page_id)
    assert _done(token).json() == {"state": "not_finished", "email": NEW, "line": ""}
    assert _make(token).status_code == 400
    stripe.finish(page_id)
    assert _done(token).json()["state"] == "make_account"
    assert _make(token, password="short").json()["password"]

    other_browser = APIClient()
    assert _done(token, other_browser).json()["state"] == "later"
    assert _make(token, other_browser).status_code == 400

    made = _make(token)

    assert made.status_code == 201, made.content
    assert made.json()["email"] == NEW
    user = User.objects.get(username=NEW)
    card = Card.objects.get()
    assert card.user == user
    assert card.joined_at is not None
    assert not PendingSignUp.objects.exists()
    assert _BROWSER[0].get("/api/auth/me/").status_code == 200
    # A second try, from any browser, is refused: the account is made.
    assert _make(token).status_code == 400
    assert _done(token).json()["state"] == "account"


@pytest.mark.usefixtures("offer_on")
def test_the_done_page_cannot_make_the_account_after_24_hours_or_without_the_token(
    stripe: FakeStripeWithPay,
) -> None:
    token = _add_card_for(stripe, NEW)
    assert APIClient().get(f"{PAY}done/not-a-token/").status_code == 404
    assert _make("not-a-token").status_code == 400
    CardPage.objects.update(opened_at=timezone.now() - timedelta(hours=25))

    assert _done(token).json()["state"] == "later"
    assert _make(token).status_code == 400
    assert not User.objects.filter(username=NEW).exists()


@pytest.mark.usefixtures("offer_on")
def test_a_waiting_card_joins_the_account_made_by_the_emailed_invite(
    stripe: FakeStripeWithPay,
) -> None:
    _add_card_for(stripe, NEW)
    Card.objects.update(saved_at=timezone.now() - timedelta(days=40))
    invite = Invite.objects.get(email=NEW)

    made = APIClient().post(f"/api/auth/invites/{invite.token}/", {"password": PASSWORD})

    assert made.status_code == 200, made.content
    user = User.objects.get(username=NEW)
    card = Card.objects.get()
    assert card.user == user
    month = founding_offer.month(user)
    assert month is not None and month.kind == "free_until_launch"
    # Its months start when the account is made, not when the card was saved.
    assert month.starts_at == card.joined_at
    assert founding_offer.ads_begun(user) == card.ads_a_month


@pytest.mark.usefixtures("offer_on")
@pytest.mark.parametrize("by", ["invite", "reset"])
def test_a_card_for_an_email_only_typed_on_a_shops_link_waits_for_its_password(
    stripe: FakeStripeWithPay, by: str
) -> None:
    user = User(username=NEW, email=NEW)
    user.set_unusable_password()
    user.save()
    ShopLink.objects.create(shop_name="Shop", email=NEW, email_typed=True, account=user)

    done = _done(_add_card_for(stripe, NEW)).json()
    assert done["state"] == "set_password"
    assert Card.objects.get().user is None
    assert founding_offer.offer_for(user) is None  # No second card while this one waits.

    if by == "invite":  # The link we emailed with the card.
        address = f"/api/auth/invites/{Invite.objects.get(email=NEW).token}/"
    else:
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        address = f"/api/auth/password-reset/{uid}/{emails.password_links.make_token(user)}/"
    assert APIClient().post(address, {"password": PASSWORD}).status_code == 200
    assert Card.objects.get().user == user


def _typed_email_shop() -> tuple[User, APIClient]:
    """An account made by a shop's own link with a typed email, and its signed-in browser."""
    user = User(username=NEW, email=NEW)
    user.set_unusable_password()
    user.save()
    ShopLink.objects.create(shop_name="Shop", email=NEW, email_typed=True, account=user)
    app = APIClient()
    app.force_login(user)
    return user, app


def _charged() -> list[tuple[str, int]]:
    founding_offer.launch()
    return [(one.outcome, one.dollars) for one in founding_offer.charge_the_cards()]


@pytest.mark.usefixtures("offer_on")
@pytest.mark.parametrize("typed", ["", NEW])
def test_signed_in_a_card_for_a_typed_email_is_the_accounts_at_once(
    stripe: FakeStripeWithPay, typed: str
) -> None:
    user, app = _typed_email_shop()
    page = _page_id(_tap(typed, app))
    _finish(stripe, page)

    assert _done(_token(stripe, page), app).json()["state"] == "account"
    assert Card.objects.get().user == user
    assert founding_offer.offer_for(user) is None
    # Nor from another browser, signed out.
    assert _tap(NEW).json() == {"url": None, "detail": pay_link.NOTHING}
    assert _charged() == [("paid", 20)]


@pytest.mark.usefixtures("offer_on")
@pytest.mark.parametrize("signed_in_first", [True, False])
def test_two_pages_open_for_one_typed_email_keep_one_card(
    stripe: FakeStripeWithPay, signed_in_first: bool
) -> None:
    _, app = _typed_email_shop()
    pages = [_page_id(_tap("", app)), _page_id(_tap(NEW))]
    for page in pages if signed_in_first else reversed(pages):
        _finish(stripe, page)
        founding_offer.record(page)
    assert Card.objects.count() == 1
    assert _charged() == [("paid", 20)]


@pytest.mark.usefixtures("offer_on")
def test_a_failed_waiting_card_is_paid_signed_in_at_the_agreed_price_once(
    stripe: FakeStripeWithPay,
) -> None:
    user, app = _typed_email_shop()
    _add_card_for(stripe, NEW)
    _launch()
    Card.objects.update(failed_at=timezone.now(), failed_reason="declined")
    OfferSettings.objects.update(price=49)

    page = _page_id(_tap("", app))
    assert stripe.pay_pages[page]["amount"] == 20
    _finish(stripe, page)
    assert _done(_token(stripe, page), app).json()["state"] == "account"

    card = Card.objects.get()
    assert card.user == user and card.paid_at is not None
    month = founding_offer.month(user)
    assert month is not None and month.kind == "paid"
    assert founding_offer.ads_begun(user) == card.ads_a_month
    assert _tap(NEW).json()["url"] is None


@pytest.mark.usefixtures("offer_on")
def test_signed_in_a_card_for_another_email_is_not_the_accounts(
    stripe: FakeStripeWithPay,
) -> None:
    _, app = _typed_email_shop()
    page = _page_id(_tap("friend@shop.test", app))
    _finish(stripe, page)
    founding_offer.record(page)
    card = Card.objects.get()
    assert (card.user, card.email) == (None, "friend@shop.test")


@pytest.mark.usefixtures("offer_on")
def test_a_waiting_card_joins_the_account_made_by_the_sign_up_link(
    stripe: FakeStripeWithPay,
) -> None:
    _add_card_for(stripe, NEW)
    link = SignUpLink.objects.create()
    APIClient().post(f"/api/auth/invites/{link.token}/", {"email": NEW, "password": PASSWORD})
    confirm = mail.outbox[-1].body.split("/confirm/", 1)[1].split()[0]

    made = APIClient().post(f"/api/auth/confirm/{confirm}/")

    assert made.status_code == 200, made.content
    assert Card.objects.get().user == User.objects.get(username=NEW)


@pytest.mark.usefixtures("offer_on")
def test_after_launch_a_waiting_payment_starts_its_paid_month_when_the_account_is_made(
    stripe: FakeStripeWithPay,
) -> None:
    _launch()
    token = _add_card_for(stripe, NEW)

    card = Card.objects.get()
    assert card.user is None and card.paid_at is not None
    [receipt] = [sent for sent in mail.outbox if sent.to == [NEW]]
    assert receipt.subject == "Your AdForge receipt"
    assert "30 days after you make your account" in receipt.body
    assert f"{SITE}/invite/" in receipt.body
    Card.objects.update(paid_at=timezone.now() - timedelta(days=20))

    assert _make(token).status_code == 201
    user = User.objects.get(username=NEW)
    month = founding_offer.month(user)
    assert month is not None and month.kind == "paid"
    assert month.starts_at == Card.objects.get().joined_at
    # Paid before it had an account: only the paid month counts, no month before launch.
    assert founding_offer.ads_begun(user) == card.ads_a_month
    assert ad_limit.allowed(user) == ad_limit.free_ads(user) + card.ads_a_month


@pytest.mark.usefixtures("offer_on")
def test_charge_the_cards_charges_a_waiting_card_and_a_failed_one_pays_on_the_pay_link(
    stripe: FakeStripeWithPay, staff: User
) -> None:
    _add_card_for(stripe, NEW)
    _add_card_for(stripe, "later@shop.test")
    stripe.declines["pm_cs_2"] = "Your card was declined."
    mail.outbox.clear()

    signed_in_client(staff).post(CHARGE)

    paid = Card.objects.get(email=NEW)
    assert paid.paid_at is not None
    [receipt] = [sent for sent in mail.outbox if sent.to == [NEW]]
    assert f"{SITE}/invite/" in receipt.body
    [failed] = [sent for sent in mail.outbox if sent.to == ["later@shop.test"]]
    assert f"{SITE}/pay?email=later%40shop.test" in failed.body

    page_id = _page_id(_tap("later@shop.test"))
    assert stripe.pay_pages[page_id]["amount"] == 20
    stripe.pay(page_id)
    assert _done(_token(stripe, page_id)).json()["state"] == "make_account"
    retried = Card.objects.get(email="later@shop.test")
    assert retried.paid_at is not None and retried.failed_at is None


@pytest.mark.usefixtures("offer_on")
def test_staff_charge_one_waiting_card(stripe: FakeStripeWithPay, staff: User) -> None:
    _add_card_for(stripe, NEW)
    _add_card_for(stripe, "later@shop.test")

    answer = signed_in_client(staff).post(
        "/api/auth/people/waiting/charge/", {"email": NEW, "price": 20}, format="json"
    )

    states = {
        row["email"]: (row["card"]["state"], row["price"]) for row in answer.json()["waiting"]
    }
    assert states == {NEW: ("paid", 20), "later@shop.test": ("on_file", 20)}


@pytest.mark.usefixtures("offer_on")
def test_people_shows_waiting_cards_counts_them_and_removes_one(
    stripe: FakeStripeWithPay, staff: User
) -> None:
    _add_card_for(stripe, NEW)
    api = signed_in_client(staff)

    [row] = api.get("/api/auth/people/waiting/").json()
    assert row["email"] == NEW and row["card"]["state"] == "on_file"
    totals = api.get("/api/auth/people/cards/").json()
    assert totals["on_file"] == 1 and totals["taken"] == 1
    assert signed_in_client(_shop()).get("/api/auth/people/waiting/").status_code == 403

    token = _token(stripe, "cs_1")
    removed = api.post("/api/auth/people/waiting/remove/", {"email": NEW}, format="json").json()

    # A removed card no longer waits: no row, and the done page can't make the account.
    assert removed == {"waiting": []}
    assert _make(token).status_code == 400
    assert stripe.removed == ["pm_cs_1"]
    assert api.get("/api/auth/people/cards/").json()["taken"] == 0
    # A removed card is never charged, and the email can add a card again.
    assert api.get(CHARGE).json()["cards"] == 0
    assert _tap(NEW).status_code == 201
