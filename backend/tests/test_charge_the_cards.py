"""Staff charge every card on file once on launch day (spec #1544, ticket #1547): the confirm
step, one charge per card, receipts, failed charges and their retry box, the launch time, a
card saved after launch, and never charging anyone twice. Stripe is faked at
accounts/payments.py; no test calls it."""

import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs

import pytest
import stripe as stripe_library
from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from pytest_django import Settings

from accounts import founding_offer, payments
from accounts.api import _charge_note
from accounts.models import Card, OfferSettings
from accounts.tasks import charge_the_cards

from .conftest import shop_owner, signed_in_client
from .test_card_on_file import (
    MONTH,
    FakeStripe,
    _add_card,
    _chat,
    _limit,
    _shop,
    _use,
    _webhook,
)

pytestmark = [pytest.mark.usefixtures("three_free_ads"), pytest.mark.django_db(transaction=True)]

CHARGE = "/api/auth/people/charge/"


@dataclass
class ChargingStripe(FakeStripe):
    """Stripe that also charges saved cards. Like Stripe, a charge sent again with the same
    idempotency key answers the first one and charges nothing new (until `forget()`, as
    Stripe forgets a key after 24 hours), and every charge stays listed on its Customer."""

    charges: list[dict[str, Any]] = field(default_factory=list)
    answered: dict[str, payments.Charge] = field(default_factory=dict)
    declines: dict[str, str] = field(default_factory=dict)
    unreachable: set[str] = field(default_factory=set)
    # Stripe charges, but its answer never reaches the app.
    answer_lost: set[str] = field(default_factory=set)
    # Called once Stripe has the charge in hand, before it answers.
    while_charging: Any = None

    def forget(self) -> None:
        self.answered.clear()

    def charge_saved_card(
        self,
        *,
        customer_id: str,
        payment_method_id: str,
        dollars: int,
        idempotency_key: str,
        card_ref: str,
    ) -> payments.Charge:
        if payment_method_id in self.unreachable:
            raise payments.StripeFailed("Stripe is down")
        if idempotency_key in self.answered:
            return self.answered[idempotency_key]
        if self.while_charging is not None:
            self.while_charging()
        number = len(self.charges) + 1
        reason = self.declines.get(payment_method_id)
        answer = (
            payments.Charge(paid=False, payment_id=f"pi_{number}", reason=reason)
            if reason
            else payments.Charge(paid=True, payment_id=f"pi_{number}")
        )
        self.charges.append(
            {
                "customer": customer_id,
                "card": payment_method_id,
                "dollars": dollars,
                "ref": card_ref,
                "answer": answer,
            }
        )
        self.answered[idempotency_key] = answer
        if payment_method_id in self.answer_lost:
            raise payments.StripeFailed("Timed out")
        return answer

    def paid_charge(self, *, customer_id: str, card_ref: str) -> payments.PaidCharge | None:
        for made in self.charges:
            if made["customer"] == customer_id and made["ref"] == card_ref and made["answer"].paid:
                return payments.PaidCharge(made["answer"].payment_id, made["dollars"])
        return None


@pytest.fixture
def stripe(monkeypatch: pytest.MonkeyPatch) -> Iterator[ChargingStripe]:
    fake = ChargingStripe()
    for name in (
        "open_card_page",
        "saved_card",
        "remove_card",
        "finished_page",
        "charge_saved_card",
        "paid_charge",
    ):
        monkeypatch.setattr(payments, name, getattr(fake, name))
    yield fake


@pytest.fixture(autouse=True)
def no_run_going() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def offer_on(settings: Settings, stripe: ChargingStripe) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - MONTH * 3).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"
    settings.STRIPE_WEBHOOK_SECRET = "whsec_fake"
    settings.PUBLIC_APP_URL = "https://app.example.test"


@pytest.fixture
def staff() -> User:
    return User.objects.create_user(
        "julian@adforge.test", "julian@adforge.test", "pw", is_staff=True
    )


def _card_on_file(user: User, **more: Any) -> Card:
    fields: dict[str, Any] = {"price": 20, "ads_a_month": 30} | more
    return Card.objects.create(
        user=user,
        stripe_customer_id=f"cus_{user.pk}",
        payment_method_id=f"pm_{user.pk}",
        brand="visa",
        last4="4242",
        terms_version=founding_offer.current_terms(),
        **fields,
    )


def _launched_at() -> Any:
    return OfferSettings.objects.get(pk=founding_offer.current().pk).launched_at


def _staff_summaries() -> list[Any]:
    return [sent for sent in mail.outbox if sent.subject.startswith("Charge the cards")]


# The button and its confirm step.


@pytest.mark.usefixtures("offer_on")
def test_only_staff_charge_and_the_confirm_step_names_the_cards_and_the_total(
    stripe: ChargingStripe, staff: User
) -> None:
    _card_on_file(_shop(1))
    _card_on_file(_shop(2), price=25)
    _card_on_file(_shop(3), removed_at=timezone.now(), removed_by=staff)
    _card_on_file(_shop(4), paid_at=timezone.now(), payment_id="pi_0")
    shop = signed_in_client(_shop(5))

    assert shop.get(CHARGE).status_code == 403
    assert shop.post(CHARGE).status_code == 403
    assert stripe.charges == []

    preview = signed_in_client(staff).get(CHARGE).json()

    assert preview == {"cards": 2, "total_usd": 45, "running": False, "launched_at": None}
    assert stripe.charges == []
    assert _launched_at() is None


def test_with_the_offer_off_there_is_no_charge_endpoint(staff: User) -> None:
    api = signed_in_client(staff)

    assert api.get(CHARGE).status_code == 404
    assert api.post(CHARGE).status_code == 404


# One press.


@pytest.mark.usefixtures("offer_on")
def test_one_press_charges_each_card_once_starts_its_paid_month_and_sends_one_receipt(
    stripe: ChargingStripe, staff: User
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)
    _use(chat, 5)
    _card_on_file(_shop(2), price=25, ads_a_month=40)
    _card_on_file(_shop(3), removed_at=timezone.now(), removed_by=staff)
    _card_on_file(_shop(4), paid_at=timezone.now(), payment_id="pi_0")
    mail.outbox.clear()

    pressed = signed_in_client(staff).post(CHARGE)

    assert pressed.status_code == 202, pressed.content
    shop2 = User.objects.get(email="shop2@shop.test")
    assert sorted((charge["card"], charge["dollars"]) for charge in stripe.charges) == sorted(
        [("pm_cs_1", 20), (f"pm_{shop2.pk}", 25)]
    )
    mine = Card.objects.get(user=owner)
    assert mine.paid_at is not None and mine.payment_id.startswith("pi_")
    other = Card.objects.get(user__email="shop2@shop.test")
    assert other.paid_at is not None
    limit = _limit(api, chat)
    assert limit["month"]["kind"] == "paid"
    assert (limit["month"]["left"], limit["month"]["of"]) == (30, 30)
    assert limit["offer"] is None
    receipts = [sent for sent in mail.outbox if sent.subject == "Your AdForge receipt"]
    assert sorted(sent.to[0] for sent in receipts) == ["owner@shop.test", "shop2@shop.test"]
    assert "$25" in next(sent.body for sent in receipts if sent.to == ["shop2@shop.test"])
    [summary] = _staff_summaries()
    assert "2 paid" in summary.subject and "0 failed" in summary.subject
    assert "$45" in summary.body
    people = signed_in_client(staff).get("/api/auth/people/").json()
    states = {row["email"]: row.get("card", {}).get("state") for row in people}
    assert states["owner@shop.test"] == "paid"
    assert states["shop3@shop.test"] == "removed"


@pytest.mark.usefixtures("offer_on")
def test_the_first_press_records_launch_and_later_presses_keep_it(
    stripe: ChargingStripe, staff: User
) -> None:
    api = signed_in_client(staff)

    api.post(CHARGE)
    first = _launched_at()
    api.post(CHARGE)

    assert first is not None
    assert _launched_at() == first
    assert api.get(CHARGE).json()["launched_at"] is not None


# One shop's Charge button (ADR 0073).


def _charge_card(staff: User, user: User, price: int = 20) -> Any:
    url = f"/api/auth/people/{user.pk}/charge-card/"
    return signed_in_client(staff).post(url, {"price": price}, format="json")


@pytest.mark.usefixtures("offer_on")
def test_one_shop_is_charged_its_price_before_launch_and_nobody_else(
    stripe: ChargingStripe, staff: User
) -> None:
    user = _shop(1)
    _card_on_file(user, price=12)
    _card_on_file(_shop(2))
    assert _charge_card(user, user).status_code == 403

    # The $20 staff confirmed isn't its price any more: nothing is charged.
    stale = _charge_card(staff, user).json()
    assert (stale["card"]["state"], stale["price"]) == ("on_file", 12)
    assert "price changed" in stale["detail"]
    assert stripe.charges == []

    row = _charge_card(staff, user, 12).json()

    assert (row["card"]["state"], row["price"]) == ("paid", 12)
    assert "detail" not in row
    assert [charge["dollars"] for charge in stripe.charges] == [12]
    month = founding_offer.month(user)
    assert month is not None and month.kind == "paid"
    assert [sent.subject for sent in mail.outbox if sent.to == ["shop1@shop.test"]] == [
        "Your AdForge receipt"
    ]
    # Everyone else is still offered to add a card for later, not to pay today.
    assert _launched_at() is None

    assert _charge_card(staff, user, 12).json()["card"]["state"] == "paid"
    assert len(stripe.charges) == 1


@pytest.mark.usefixtures("offer_on")
def test_one_shops_failed_charge_ends_as_a_launch_day_one_does(
    stripe: ChargingStripe, staff: User
) -> None:
    user = _shop(1)
    stripe.declines[_card_on_file(user).payment_method_id] = "Your card was declined."

    row = _charge_card(staff, user).json()

    assert (row["card"]["state"], row["card"]["reason"]) == ("failed", "Your card was declined.")
    offer = founding_offer.offer_for(user)
    assert offer is not None and offer["kind"] == "retry"
    assert [sent.subject for sent in mail.outbox if sent.to == ["shop1@shop.test"]] == [
        "We couldn't charge your card"
    ]


@pytest.mark.usefixtures("offer_on")
def test_one_shops_charge_stripe_never_got_leaves_the_card_on_file_and_says_so(
    stripe: ChargingStripe, staff: User
) -> None:
    user = _shop(1)
    stripe.unreachable.add(_card_on_file(user).payment_method_id)

    row = _charge_card(staff, user).json()

    assert row["card"]["state"] == "on_file"
    assert "Press Charge again" in row["detail"]


@pytest.mark.usefixtures("offer_on")
@pytest.mark.parametrize("by_shop", [True, False])
def test_a_card_charged_with_a_lost_answer_is_paid_when_it_is_removed(
    stripe: ChargingStripe, staff: User, by_shop: bool
) -> None:
    user = _shop(1)
    card = _card_on_file(user)
    stripe.answer_lost.add(card.payment_method_id)
    assert _charge_card(staff, user).json()["card"]["state"] == "on_file"
    founding_offer.set_price(user, 12, staff)

    if by_shop:
        assert signed_in_client(user).post("/api/auth/card/remove/").status_code == 409
    else:
        url = f"/api/auth/people/{user.pk}/remove-card/"
        assert "already charged" in signed_in_client(staff).post(url).json()["detail"]

    card.refresh_from_db()
    assert (card.removed_at, card.payment_id, card.price) == (None, "pi_1", 20)
    month = founding_offer.month(user)
    assert month is not None and month.kind == "paid"
    assert stripe.removed == []
    assert [sent.subject for sent in mail.outbox] == ["Your AdForge receipt"]


@pytest.mark.usefixtures("offer_on")
def test_a_card_removed_while_stripe_cant_say_if_it_was_charged_has_staff_look(
    stripe: ChargingStripe, staff: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(**_: Any) -> None:
        raise payments.StripeFailed("Stripe is down")

    user = _shop(1)
    card = _card_on_file(user)
    monkeypatch.setattr(payments, "paid_charge", down)

    assert signed_in_client(user).post("/api/auth/card/remove/").status_code == 200

    card.refresh_from_db()
    assert card.removed_at is not None
    [told] = mail.outbox
    assert "look for a payment" in told.body


def test_a_press_while_another_is_charging_says_so() -> None:
    assert "being charged already" in str(_charge_note(None, "on_file"))
    assert _charge_note(None, "paid") == {}


@pytest.mark.usefixtures("offer_on")
def test_a_card_a_shop_removes_and_adds_again_goes_on_with_its_month(staff: User) -> None:
    now = timezone.now()
    day = timedelta(days=1)
    user = _shop(1)
    # Off and on again within its first month, by the shop itself.
    _card_on_file(user, saved_at=now - 25 * day, removed_at=now - 24 * day, removed_by=user)
    _card_on_file(user, saved_at=now - 23 * day, removed_at=now - 22 * day, removed_by=user)
    live = _card_on_file(user, saved_at=now - 21 * day)

    month = founding_offer.month(user, now)

    assert month is not None and month.starts_at == now - 25 * day
    assert founding_offer.ads_begun(user, now) == 30
    # Its second month begins as if the card had never been off.
    assert founding_offer.ads_begun(user, now + 6 * day) == 60
    # A card staff took off, and one added after its month ended, start a month of their own.
    Card.objects.exclude(pk=live.pk).update(removed_by=staff)
    assert founding_offer.ads_begun(user, now) == 90
    Card.objects.exclude(pk=live.pk).update(removed_by=user)
    Card.objects.filter(pk=live.pk).update(saved_at=now + 10 * day)
    assert founding_offer.ads_begun(user, now + 11 * day) == 60


# Never twice.


@pytest.mark.usefixtures("offer_on")
def test_a_second_press_and_a_retried_task_charge_nobody_twice(
    stripe: ChargingStripe, staff: User
) -> None:
    _card_on_file(_shop(1))
    _card_on_file(_shop(2))
    api = signed_in_client(staff)

    api.post(CHARGE)
    api.post(CHARGE)
    charge_the_cards()

    assert len(stripe.charges) == 2
    assert len([sent for sent in mail.outbox if sent.subject == "Your AdForge receipt"]) == 2
    assert api.get(CHARGE).json()["cards"] == 0


@pytest.mark.usefixtures("offer_on")
def test_a_card_being_charged_is_left_alone_by_a_second_run(stripe: ChargingStripe) -> None:
    card = _card_on_file(_shop(1))
    stripe.answered = _ForgetfulAnswers()  # Only the app's own lock stops a second charge.
    inside, go_on = threading.Event(), threading.Event()
    other: list[Any] = []

    def hold() -> None:
        inside.set()
        assert go_on.wait(10)

    stripe.while_charging = hold

    def first() -> None:
        try:
            other.append(founding_offer.charge(card.pk))
        finally:
            connection.close()

    running = threading.Thread(target=first)
    running.start()
    assert inside.wait(10)
    stripe.while_charging = None

    second = founding_offer.charge(card.pk)
    go_on.set()
    running.join()

    assert second is None
    assert [one.outcome for one in other] == ["paid"]
    assert len(stripe.charges) == 1


class _ForgetfulAnswers(dict[str, payments.Charge]):
    """Stripe's idempotency turned off."""

    def __contains__(self, key: object) -> bool:
        return False


@pytest.mark.usefixtures("offer_on")
def test_a_press_while_a_run_is_going_starts_no_second_run(
    stripe: ChargingStripe, staff: User
) -> None:
    _card_on_file(_shop(1))
    run = founding_offer.start_run()
    assert run is not None
    api = signed_in_client(staff)

    pressed = api.post(CHARGE)

    assert pressed.json()["running"] is True
    assert stripe.charges == []
    assert _staff_summaries() == []
    assert api.get(CHARGE).json()["running"] is True
    charge_the_cards()
    assert stripe.charges == []


@pytest.mark.usefixtures("offer_on")
def test_a_charge_whose_answer_was_lost_is_never_made_again(
    stripe: ChargingStripe, staff: User
) -> None:
    card = _card_on_file(_shop(1))
    stripe.answer_lost.add(card.payment_method_id)
    api = signed_in_client(staff)
    api.post(CHARGE)
    card.refresh_from_db()
    assert card.paid_at is None
    stripe.answer_lost.clear()
    stripe.forget()  # A day later Stripe no longer knows the key.

    api.post(CHARGE)

    card.refresh_from_db()
    assert len(stripe.charges) == 1
    assert card.paid_at is not None
    assert card.payment_id == stripe.charges[0]["answer"].payment_id


@pytest.mark.usefixtures("offer_on")
def test_remove_card_pressed_during_a_charge_leaves_the_paid_card_as_it_is(
    stripe: ChargingStripe, staff: User
) -> None:
    user = _shop(1)
    card = _card_on_file(user)
    answers: list[Any] = []
    removing: list[threading.Thread] = []

    def staff_remove_it() -> None:
        # Staff press Remove card while the charge holds the card: it waits, then sees it paid.
        def remove() -> None:
            try:
                answers.append(
                    signed_in_client(staff).post(f"/api/auth/people/{user.pk}/remove-card/")
                )
            finally:
                connection.close()

        removing.append(threading.Thread(target=remove))
        removing[0].start()
        time.sleep(0.3)

    stripe.while_charging = staff_remove_it

    charge_the_cards()
    removing[0].join()

    card.refresh_from_db()
    assert card.paid_at is not None
    assert card.removed_at is None
    assert stripe.removed == []
    [removed] = answers
    assert removed.json()["card"]["state"] == "paid"
    assert removed.json()["detail"] == "This card was already charged, so it wasn't removed."


@pytest.mark.usefixtures("offer_on")
def test_the_charge_of_one_account_always_sends_the_same_idempotency_key(
    stripe: ChargingStripe, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = _card_on_file(_shop(1))
    keys: list[str] = []
    answer = stripe.charge_saved_card

    def keep(**given: Any) -> payments.Charge:
        keys.append(given["idempotency_key"])
        raise payments.StripeFailed("Stripe is down")

    monkeypatch.setattr(payments, "charge_saved_card", keep)
    charge_the_cards()
    charge_the_cards()
    monkeypatch.setattr(payments, "charge_saved_card", answer)

    assert len(keys) == 2 and keys[0] == keys[1]
    assert str(card.pk) in keys[0]


# What is skipped.


@pytest.mark.usefixtures("offer_on")
def test_a_removed_card_and_an_account_that_paid_are_never_charged(
    stripe: ChargingStripe, staff: User
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)
    signed_in_client(staff).post(f"/api/auth/people/{shop_owner().pk}/remove-card/")
    _card_on_file(_shop(2), paid_at=timezone.now(), payment_id="pi_0")

    signed_in_client(staff).post(CHARGE)

    assert stripe.charges == []
    [summary] = _staff_summaries()
    assert "0 paid" in summary.subject


# A failed charge.


@pytest.mark.usefixtures("offer_on")
@pytest.mark.parametrize(
    "reason",
    [
        "Your card was declined.",
        "The bank asked the cardholder to confirm the charge. Your card was declined.",
    ],
)
def test_a_failed_charge_is_recorded_ends_the_month_emails_the_shop_and_shows_retry(
    stripe: ChargingStripe, staff: User, reason: str
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)
    stripe.declines["pm_cs_1"] = reason
    mail.outbox.clear()

    signed_in_client(staff).post(CHARGE)

    card = Card.objects.get(user=shop_owner())
    assert card.paid_at is None
    assert card.failed_at is not None
    assert card.failed_reason == reason
    limit = _limit(api, chat)
    assert limit["month"] is None
    assert limit["offer"]["kind"] == "retry"
    [failed] = [sent for sent in mail.outbox if sent.to == ["owner@shop.test"]]
    assert failed.subject == "We couldn't charge your card"
    assert f"https://app.example.test/chats/{chat.pk}" in failed.body
    assert "$20" in failed.body
    [summary] = _staff_summaries()
    assert "0 paid" in summary.subject and "1 failed" in summary.subject
    assert "owner@shop.test" in summary.body and reason in summary.body
    row = next(
        row
        for row in signed_in_client(staff).get("/api/auth/people/").json()
        if row["email"] == "owner@shop.test"
    )
    assert row["card"]["state"] == "failed"
    assert row["card"]["reason"] == reason

    signed_in_client(staff).post(CHARGE)

    assert len(stripe.charges) == 1


@pytest.mark.usefixtures("offer_on")
def test_when_stripe_cannot_be_reached_the_card_stays_on_file_for_the_next_press(
    stripe: ChargingStripe, staff: User
) -> None:
    card = _card_on_file(_shop(1))
    stripe.unreachable.add(card.payment_method_id)
    api = signed_in_client(staff)

    api.post(CHARGE)

    card.refresh_from_db()
    assert (card.paid_at, card.failed_at) == (None, None)
    [summary] = _staff_summaries()
    assert "Stripe didn't answer" in summary.body
    assert api.get(CHARGE).json()["cards"] == 1
    stripe.unreachable.clear()

    api.post(CHARGE)

    card.refresh_from_db()
    assert card.paid_at is not None


# After launch.


@pytest.mark.usefixtures("offer_on")
def test_a_card_saved_after_launch_is_charged_at_once(stripe: ChargingStripe, staff: User) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    started = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    page_id = started.json()["url"].rsplit("/", 1)[1]
    signed_in_client(staff).post(CHARGE)
    assert stripe.charges == []
    stripe.finish(page_id)
    mail.outbox.clear()

    assert _webhook(page_id).status_code == 200

    assert [charge["card"] for charge in stripe.charges] == [f"pm_{page_id}"]
    card = Card.objects.get(user=shop_owner())
    assert card.paid_at is not None
    assert _limit(api, chat)["month"]["kind"] == "paid"
    assert [sent.subject for sent in mail.outbox if sent.to == ["owner@shop.test"]] == [
        "Your AdForge receipt"
    ]
    api.post("/api/auth/card/check/", format="json")
    assert len(stripe.charges) == 1


@pytest.mark.usefixtures("offer_on")
def test_a_card_saved_before_launch_is_not_charged_until_the_press(
    stripe: ChargingStripe,
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)

    assert stripe.charges == []
    assert Card.objects.get(user=shop_owner()).paid_at is None


# The real Stripe library, offline.


class _FakeHttp(stripe_library.HTTPClient):
    name = "fake"

    def __init__(self, answer: tuple[str, int]) -> None:
        super().__init__()
        self.answer = answer
        self.sent: list[tuple[str, str, dict[str, str], str]] = []

    def request(
        self, method: str, url: str, headers: Any, post_data: Any = None, **_: Any
    ) -> tuple[str, int, dict[str, str]]:
        self.sent.append((method, url, dict(headers or {}), post_data or ""))
        return self.answer[0], self.answer[1], {"request-id": "req_1"}


def _with_http(monkeypatch: pytest.MonkeyPatch, answer: tuple[str, int]) -> _FakeHttp:
    http = _FakeHttp(answer)
    monkeypatch.setattr(
        payments,
        "_client",
        lambda: stripe_library.StripeClient(
            "sk_test_fake", http_client=http, max_network_retries=0
        ),
    )
    return http


def test_the_payments_module_charges_off_session_once_per_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http = _with_http(
        monkeypatch,
        ('{"id": "pi_9", "object": "payment_intent", "status": "succeeded"}', 200),
    )

    charge = payments.charge_saved_card(
        customer_id="cus_1",
        payment_method_id="pm_1",
        dollars=20,
        idempotency_key="key-1",
        card_ref="7",
    )

    assert charge == payments.Charge(paid=True, payment_id="pi_9")
    [(method, url, headers, body)] = http.sent
    assert (method, url.split("?")[0]) == ("post", "https://api.stripe.com/v1/payment_intents")
    assert headers["Idempotency-Key"] == "key-1"
    sent = {name: values[0] for name, values in parse_qs(body).items()}
    assert sent["amount"] == "2000"
    assert sent["currency"] == "usd"
    assert (sent["customer"], sent["payment_method"]) == ("cus_1", "pm_1")
    assert (sent["off_session"], sent["confirm"]) == ("true", "true")
    assert sent["metadata[card]"] == "7"


def test_the_payments_module_answers_a_card_that_needs_its_holder_as_unpaid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_http(
        monkeypatch,
        (
            '{"error": {"type": "card_error", "code": "authentication_required",'
            ' "message": "This payment requires authentication.",'
            ' "payment_intent": {"id": "pi_7", "object": "payment_intent",'
            ' "status": "requires_payment_method"}}}',
            402,
        ),
    )

    charge = payments.charge_saved_card(
        customer_id="cus_1",
        payment_method_id="pm_1",
        dollars=20,
        idempotency_key="key-2",
        card_ref="7",
    )

    assert charge.paid is False
    assert charge.payment_id == "pi_7"
    assert "confirm the charge" in charge.reason


def test_the_payments_module_says_stripe_failed_when_it_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_http(monkeypatch, ('{"error": {"type": "api_error", "message": "Down"}}', 500))

    with pytest.raises(payments.StripeFailed):
        payments.charge_saved_card(
            customer_id="cus_1",
            payment_method_id="pm_1",
            dollars=20,
            idempotency_key="key-3",
            card_ref="7",
        )


def _charge(**more: Any) -> payments.Charge:
    return payments.charge_saved_card(
        customer_id="cus_1",
        payment_method_id="pm_1",
        dollars=20,
        idempotency_key="key-4",
        card_ref="7",
        **more,
    )


def test_the_payments_module_answers_a_charge_left_unfinished_as_unpaid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_http(
        monkeypatch,
        ('{"id": "pi_5", "object": "payment_intent", "status": "requires_action"}', 200),
    )

    charge = _charge()

    assert charge == payments.Charge(
        paid=False, payment_id="pi_5", reason="Stripe left the charge requires_action."
    )


def test_the_payments_module_answers_a_card_stripe_cannot_charge_as_unpaid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_http(
        monkeypatch,
        (
            '{"error": {"type": "invalid_request_error", "code": "resource_missing",'
            ' "message": "No such PaymentMethod: pm_1"}}',
            400,
        ),
    )

    charge = _charge()

    assert charge.paid is False
    assert "No such PaymentMethod" in charge.reason


def test_the_payments_module_finds_a_charge_already_made_for_the_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    intents: list[dict[str, Any]] = [
        {"id": "pi_1", "status": "succeeded", "amount": 2000, "metadata": {"card": "8"}},
        {"id": "pi_2", "status": "requires_payment_method", "metadata": {"card": "7"}},
        {"id": "pi_3", "status": "succeeded", "amount": 1000, "metadata": {"card": "7"}},
    ]
    body = {
        "object": "list",
        "url": "/v1/payment_intents",
        "has_more": False,
        "data": [{"object": "payment_intent", **one} for one in intents],
    }
    http = _with_http(monkeypatch, (json.dumps(body), 200))

    assert payments.paid_charge(customer_id="cus_1", card_ref="7") == payments.PaidCharge(
        "pi_3", 10
    )
    assert payments.paid_charge(customer_id="cus_1", card_ref="9") is None
    method, url, _, _ = http.sent[0]
    assert method == "get" and "customer=cus_1" in url
