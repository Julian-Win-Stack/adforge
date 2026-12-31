"""A shop adds a card and gets its ads a month (spec #1544, ticket #1546): the offer in the
chat's limit, the Stripe card page and its return, months, the offer staying
open past its spots number, and People's Remove card.
Stripe is faked at accounts/payments.py; no test calls it."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import ad_limit, founding_offer, payments
from accounts.models import Card, CardPage, OfferSettings
from chat.models import Session
from gateway.fake import turn
from jobs.models import Job

from .conftest import ScriptedProducer, shop_owner, signed_in_client
from .test_plan_card import _answer, _card_shown, _the_card

pytestmark = [pytest.mark.usefixtures("three_free_ads"), pytest.mark.django_db(transaction=True)]

LINES = [
    "First 20 shops:",
    "Download this ad and make unlimited ads from today",
    "Nothing is charged for at least 14 days | I email you before any charge.",
    "$20 once for one month of unlimited videos. No renewal. | Is $20 a problem? Email"
    " hello@adforge.media for a discount.",
    "Money back for 14 days",
]
CARD_OFFER = {
    "kind": "card",
    "founder_note": "Hi, I'm Julian. I build AdForge by myself.\nI need 10 paying shops to get into"
    " a startup program. Will you be one? Add your card and I work for you: I fix what is wrong in"
    " your ads, and I build what your shop asks for. If $20 is a problem for you, email me at"
    " hello@adforge.media and I will give you a discount.",
    "video": None,
    "lines": LINES,
    "note": "",
    "button": "Add your card",
    "button_note": "Changed your mind? Press Remove my card in the app and you are never charged.",
    "small_print": "Your card is kept by Stripe. I never see the number.",
    "terms_url": "/terms",
}
MONTH = timedelta(days=30)
NOW = timezone.now()


@dataclass
class FakeStripe:
    """Stripe as the payments module sees it: card pages that a test finishes or leaves."""

    pages: dict[str, dict[str, Any]] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    customers: int = 0
    remove_fails: bool = False
    open_fails: bool = False

    def open_card_page(
        self, *, email: str, customer_id: str | None, success_url: str, cancel_url: str
    ) -> payments.Page:
        if self.open_fails:
            raise payments.StripeFailed("Stripe is down")
        if customer_id is None:
            self.customers += 1
            customer_id = f"cus_{self.customers}"
        page_id = f"cs_{len(self.pages) + 1}"
        self.pages[page_id] = {
            "email": email,
            "customer": customer_id,
            "success_url": success_url,
            "cancel_url": cancel_url,
            "finished": False,
        }
        return payments.Page(
            id=page_id, url=f"https://stripe.test/{page_id}", customer_id=customer_id
        )

    def finish(self, page_id: str) -> None:
        self.pages[page_id]["finished"] = True

    def saved_card(self, page_id: str) -> payments.SavedCard | None:
        page = self.pages.get(page_id)
        if page is None or not page["finished"]:
            return None
        return payments.SavedCard(
            customer_id=page["customer"],
            payment_method_id=f"pm_{page_id}",
            brand="visa",
            last4="4242",
        )

    def remove_card(self, payment_method_id: str) -> None:
        if self.remove_fails:
            raise payments.StripeFailed("Stripe is down")
        self.removed.append(payment_method_id)

    def paid_charge(self, *, customer_id: str, card_ref: str) -> payments.PaidCharge | None:
        return None

    def finished_page(self, payload: bytes, signature: str) -> str | None:
        if signature != "good":
            raise payments.BadSignature
        return payload.decode() or None


@pytest.fixture
def stripe(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStripe]:
    fake = FakeStripe()
    for name in ("open_card_page", "saved_card", "remove_card", "finished_page", "paid_charge"):
        monkeypatch.setattr(payments, name, getattr(fake, name))
    yield fake


@pytest.fixture
def offer_on(settings: Settings, stripe: FakeStripe) -> None:
    # Far enough back that ads moved a month into the past still count.
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=90)).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"
    settings.STRIPE_WEBHOOK_SECRET = "whsec_fake"


@pytest.fixture
def staff() -> User:
    return User.objects.create_user(
        "julian@adforge.test", "julian@adforge.test", "pw", is_staff=True
    )


def _chat(owner: User | None = None) -> Session:
    return Session.objects.create(owner=owner or shop_owner())


def _use(chat: Session, ads: int) -> list[Job]:
    """Starts and counts `ads` ads in the chat, as picking ideas does."""
    made = []
    for _ in range(ads):
        job = Job.start(chat)
        with transaction.atomic():
            ad_limit.count(job)
        made.append(job)
    return made


def _limit(api: APIClient, chat: Session) -> Any:
    return api.get(f"/api/sessions/{chat.pk}/").json()["ad_limit"]


def _add_card(api: APIClient, stripe: FakeStripe, chat: Session) -> str:
    """Taps Add your card, finishes the Stripe page, lands back in the chat."""
    started = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    assert started.status_code == 201, started.content
    page_id: str = started.json()["url"].rsplit("/", 1)[1]
    stripe.finish(page_id)
    back = api.post("/api/auth/card/check/", format="json")
    assert back.status_code == 200, back.content
    return page_id


def _webhook(page_id: str, signature: str = "good") -> Any:
    return APIClient(enforce_csrf_checks=True).post(
        "/api/auth/stripe-webhook/",
        page_id,
        content_type="application/json",
        HTTP_STRIPE_SIGNATURE=signature,
    )


def _shift(user: User, by: timedelta) -> None:
    """Moves the account's card and counted ads `by` into the past."""
    for card in Card.objects.filter(user=user):
        card.saved_at -= by
        card.save(update_fields=["saved_at"])
    Job.with_dropped.filter(session__owner=user, counted_at__isnull=False).update(
        counted_at=F("counted_at") - by
    )


def _shop(number: int) -> User:
    return User.objects.create_user(f"shop{number}@shop.test", f"shop{number}@shop.test", "pw")


def _card_on_file(user: User, **more: Any) -> Card:
    return Card.objects.create(
        user=user,
        stripe_customer_id=f"cus_{user.pk}",
        payment_method_id=f"pm_{user.pk}",
        brand="visa",
        last4="4242",
        saved_at=timezone.now(),
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
        **more,
    )


# The switch.


def test_with_no_stripe_key_the_limit_and_endpoints_are_as_before(
    settings: Settings, stripe: FakeStripe
) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(minutes=1)).isoformat()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)

    assert _limit(api, chat) == {
        "left": 0,
        "free_left": 0,
        "asked": False,
        "paused": False,
        "free_ads": 3,
        "download_open": True,
    }
    assert api.post("/api/auth/card/", {"session": str(chat.pk)}).status_code == 404
    assert api.post("/api/auth/card/check/").status_code == 404
    assert _webhook("cs_1").status_code == 404
    assert stripe.pages == {}


@pytest.mark.usefixtures("offer_on")
def test_staff_are_never_offered_anything(staff: User) -> None:
    own = _chat(staff)
    _use(own, 5)

    assert _limit(signed_in_client(staff), own) is None
    refused = signed_in_client(staff).post("/api/auth/card/", {"session": str(own.pk)})
    assert refused.status_code == 403


# The download lock (spec #2083).


def _may_download(user: User) -> bool:
    return founding_offer.download_open(founding_offer.offer_for(user))


@pytest.mark.usefixtures("offer_on")
@pytest.mark.parametrize(
    ("card", "is_open"),
    [
        (None, False),
        ({}, True),
        ({"paid_at": NOW}, True),
        ({"failed_at": NOW, "failed_reason": "Card declined"}, False),
        ({"removed_at": NOW}, False),
        # Paid, then the card taken off: a shop that paid is never locked.
        ({"paid_at": NOW, "removed_at": NOW}, True),
    ],
    ids=["no card", "on file", "paid", "failed charge", "removed", "paid then removed"],
)
@pytest.mark.parametrize("launched", [False, True])
def test_download_is_open_for_a_card_on_file_or_a_payment(
    card: dict[str, Any] | None, is_open: bool, launched: bool
) -> None:
    owner = shop_owner()
    if launched:
        OfferSettings.objects.filter(pk=founding_offer.current().pk).update(launched_at=NOW)
    if card is not None:
        _card_on_file(owner, **card)

    assert _may_download(owner) is is_open
    limit = ad_limit.for_account(owner)
    assert limit is not None
    assert limit.as_json()["download_open"] is is_open
    # Whoever is locked has a box to open.
    assert (limit.offer is None) is is_open


@pytest.mark.usefixtures("offer_on")
def test_download_is_open_for_staff_and_for_everyone_while_the_offer_is_off(
    staff: User, settings: Settings
) -> None:
    owner = shop_owner()
    assert _may_download(staff)
    assert not _may_download(owner)
    # An email's box (pay_link.box_for) doesn't look at whether the offer is on.
    box = founding_offer._offer([])

    settings.STRIPE_SECRET_KEY = ""

    assert _may_download(owner)
    assert founding_offer.download_open(box)


# The offer and adding a card.


@pytest.mark.usefixtures("offer_on")
def test_a_shop_at_0_left_is_offered_the_card_box_with_the_saved_words() -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)

    limit = _limit(api, chat)

    assert limit["left"] == 0
    assert limit["month"] is None
    assert limit["offer"] == CARD_OFFER
    offer = founding_offer.current()
    offer.before_lines = "Only {spots} spots.\n{ads} ads for {price}."
    offer.before_button = "Save my card"
    offer.before_note = "Only {ads} ads."
    offer.before_button_note = ""
    offer.ads_a_month = 40
    offer.save()

    assert _limit(api, chat)["offer"] == {
        **CARD_OFFER,
        "lines": ["Only 20 spots.", "40 ads for $20."],
        "note": "Only 40 ads.",
        "button": "Save my card",
        "button_note": "",
    }
    polled = api.get(f"/api/sessions/{chat.pk}/messages/").headers["X-Ad-Limit"]
    assert '"Save my card"' in polled


@pytest.mark.usefixtures("offer_on", "producer_starts_page_read")
def test_adding_a_card_gives_30_ads_this_month_in_any_chat_and_tells_staff(
    stripe: FakeStripe,
    staff: User,
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    first = _chat()
    _use(first, 3)
    # The chat the Producer talks in is the shop's second product: the 3 free ads are used.
    second = Session.objects.get(pk=session_id)
    assert _limit(api, second)["left"] == 0

    started = api.post("/api/auth/card/", {"session": session_id}, format="json")

    assert started.status_code == 201
    page_id = started.json()["url"].rsplit("/", 1)[1]
    page = stripe.pages[page_id]
    assert page["email"] == "owner@shop.test"
    assert page["success_url"].endswith(f"/chats/{session_id}?card=saved")
    assert page["cancel_url"].endswith(f"/chats/{session_id}")
    stripe.finish(page_id)
    mail.outbox.clear()

    back = api.post("/api/auth/card/check/", format="json")

    assert back.status_code == 200
    body = back.json()
    assert body["saved_line"] == (
        "Your card is saved. You have unlimited video ads, free until launch day."
    )
    # With no chat given, it answers the account's limit (ticket #1585).
    assert body["ad_limit"]["left"] == 30
    card = Card.objects.get(user=shop_owner())
    assert (card.brand, card.last4, card.price, card.ads_a_month) == ("visa", "4242", 20, 30)
    assert card.terms_version == founding_offer.current_terms()
    to_staff = [sent for sent in mail.outbox if sent.to == ["julian@adforge.test"]]
    assert len(to_staff) == 1
    assert "owner@shop.test" in to_staff[0].subject
    assert "1 of 20" in to_staff[0].body
    limit = _limit(api, second)
    assert limit["offer"] is None
    assert limit["month"]["kind"] == "free_until_launch"
    assert (limit["left"], limit["month"]["left"], limit["month"]["of"]) == (30, 30, 30)
    # An ad starts in the second product's chat, through the Ideas card.
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))

    picked = _answer(api, session_id, _the_card(api, session_id)["id"], ideas=[0])

    assert picked.status_code == 201, picked.json()
    assert picked.json()["session"]["ad_limit"]["month"]["left"] == 29
    assert picked.json()["session"]["ad_limit"]["left"] == 29


@pytest.mark.usefixtures("offer_on")
def test_the_webhook_and_the_return_check_make_one_card_in_either_order(
    stripe: FakeStripe, staff: User
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    started = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    page_id = started.json()["url"].rsplit("/", 1)[1]
    stripe.finish(page_id)
    mail.outbox.clear()

    assert _webhook(page_id).status_code == 200
    assert api.post("/api/auth/card/check/").json()["saved_line"]
    assert _webhook(page_id).status_code == 200

    assert Card.objects.filter(user=shop_owner()).count() == 1
    assert len(mail.outbox) == 1
    assert _limit(api, chat)["month"]["left"] == 30


@pytest.mark.usefixtures("offer_on")
def test_a_webhook_with_a_bad_signature_is_refused(stripe: FakeStripe) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    started = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    page_id = started.json()["url"].rsplit("/", 1)[1]
    stripe.finish(page_id)

    assert _webhook(page_id, signature="forged").status_code == 400
    assert not Card.objects.exists()


@pytest.mark.usefixtures("offer_on")
def test_leaving_the_stripe_page_changes_nothing(stripe: FakeStripe) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")

    back = api.post("/api/auth/card/check/")

    assert back.status_code == 200
    assert back.json()["saved_line"] is None
    assert not Card.objects.exists()
    assert _limit(api, chat)["offer"] == CARD_OFFER


@pytest.mark.usefixtures("offer_on")
def test_the_terms_and_price_kept_are_those_when_the_button_was_tapped(
    stripe: FakeStripe, staff: User
) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    started = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    tapped_terms = founding_offer.current_terms()
    founding_offer.save({"price": 25, "ads_a_month": 10, "terms": "New terms."}, staff)
    page_id = started.json()["url"].rsplit("/", 1)[1]
    stripe.finish(page_id)

    api.post("/api/auth/card/check/")

    card = Card.objects.get(user=shop_owner())
    assert (card.price, card.ads_a_month, card.terms_version) == (20, 30, tapped_terms)


@pytest.mark.usefixtures("offer_on")
def test_a_shop_with_a_card_cannot_open_another_card_page(stripe: FakeStripe) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)

    again = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")

    assert again.status_code == 409
    assert len(stripe.pages) == 1


# Kinds of box.


@pytest.mark.usefixtures("offer_on")
def test_after_launch_the_box_asks_to_pay_and_a_failed_charge_asks_to_retry() -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    OfferSettings.objects.filter(pk=founding_offer.current().pk).update(launched_at=timezone.now())

    offer = _limit(api, chat)["offer"]

    assert offer["kind"] == "pay"
    assert offer["button"] == "Pay $20"
    assert offer["small_print"] == (
        "This is one payment of $20. It does not renew. By paying you agree to the {terms}."
    )
    assert offer["lines"][1] == (
        "$20 once. No renewal. | You pay $20 once today for one month of unlimited videos. You pay"
        " again only if you buy another month in the app."
    )
    assert not any("30" in line for line in offer["lines"])
    assert offer["note"] == ""
    assert offer["button_note"] == "One payment. No renewal."
    _card_on_file(shop_owner(), failed_at=timezone.now(), failed_reason="Card declined")

    failed = _limit(api, chat)

    assert failed["month"] is None
    assert failed["offer"]["kind"] == "retry"
    assert failed["offer"]["lines"] == [
        "We couldn't charge your card. Pay $20 for one month of AdForge."
    ]
    assert failed["offer"]["button"] == "Pay $20"
    assert (failed["offer"]["note"], failed["offer"]["button_note"]) == ("", "")


# Spots.


@pytest.mark.usefixtures("offer_on")
def test_with_more_cards_than_spots_a_shop_without_a_card_still_gets_the_offer(
    stripe: FakeStripe,
) -> None:
    offer = founding_offer.current()
    offer.spots = 2
    offer.save()
    _card_on_file(_shop(1))
    _card_on_file(_shop(2), paid_at=timezone.now(), payment_id="pi_1")
    _card_on_file(_shop(3))
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)

    assert _limit(api, chat)["offer"] == {
        **CARD_OFFER,
        "lines": ["First 2 shops:", *LINES[1:]],
        "note": "",
    }
    opened = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    assert opened.status_code == 201
    assert len(stripe.pages) == 1


# Months.


@pytest.mark.usefixtures("offer_on")
def test_a_month_runs_out_is_not_carried_over_and_a_new_one_starts_30_days_on(
    stripe: FakeStripe,
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)
    _use(chat, 20)

    assert _limit(api, chat)["month"]["left"] == 10
    _shift(owner, MONTH)

    month = _limit(api, chat)["month"]
    assert (month["left"], month["of"]) == (30, 30)
    _use(chat, 30)

    limit = _limit(api, chat)
    assert (limit["left"], limit["month"]["left"]) == (0, 0)
    assert limit["offer"] is None
    refused = Job.start(chat)
    with pytest.raises(ad_limit.LimitReached) as stopped, transaction.atomic():
        ad_limit.count(refused)
    assert stopped.value.detail == "You've used all your ads. Want to make more?"


@pytest.mark.usefixtures("offer_on")
def test_month_ads_never_use_the_free_ads(stripe: FakeStripe) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 1)
    _add_card(api, stripe, chat)

    _use(chat, 5)

    limit = _limit(api, chat)
    assert (limit["left"], limit["free_left"], limit["month"]["left"]) == (27, 2, 25)
    Card.objects.filter(user=owner).update(removed_at=timezone.now())

    after = _limit(api, chat)
    assert (after["left"], after["free_left"], after["month"]) == (2, 2, None)


@pytest.mark.usefixtures("offer_on")
def test_the_money_ceiling_grows_with_each_month_begun(stripe: FakeStripe) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    assert ad_limit.ceiling(owner) == Decimal(60)

    _add_card(api, stripe, chat)

    assert ad_limit.ceiling(owner) == Decimal(20 * (3 + 30))
    _shift(owner, MONTH + timedelta(days=1))
    assert ad_limit.ceiling(owner) == Decimal(20 * (3 + 60))


# This account has paid.


@pytest.mark.usefixtures("offer_on")
def test_paying_starts_a_30_day_month_and_sends_one_receipt(stripe: FakeStripe) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)
    _use(chat, 12)
    card = Card.objects.get(user=owner)
    mail.outbox.clear()

    founding_offer.has_paid(card, payment_id="pi_1")
    founding_offer.has_paid(Card.objects.get(pk=card.pk), payment_id="pi_1")

    limit = _limit(api, chat)
    assert limit["month"]["kind"] == "paid"
    assert (limit["month"]["left"], limit["month"]["of"]) == (30, 30)
    assert limit["offer"] is None
    assert len(mail.outbox) == 1
    receipt = mail.outbox[0]
    assert receipt.to == ["owner@shop.test"]
    assert receipt.subject == "Your AdForge receipt"
    assert receipt.body.startswith("We charged your card $20 today for one month")
    Card.objects.filter(pk=card.pk).update(paid_at=F("paid_at") - MONTH)

    after = _limit(api, chat)
    assert after["month"] is None
    assert after["offer"] is None


# People.


@pytest.mark.usefixtures("offer_on")
def test_people_show_each_card_state_and_the_totals(staff: User) -> None:
    _card_on_file(_shop(1))
    _card_on_file(_shop(2), paid_at=timezone.now(), payment_id="pi_2")
    _card_on_file(_shop(3), failed_at=timezone.now(), failed_reason="Your card was declined.")
    _card_on_file(_shop(4), removed_at=timezone.now(), removed_by=staff)
    _shop(5)

    rows = {
        row["email"]: row.get("card")
        for row in signed_in_client(staff).get("/api/auth/people/").json()
    }

    assert rows["shop1@shop.test"]["state"] == "on_file"
    assert (rows["shop1@shop.test"]["brand"], rows["shop1@shop.test"]["last4"]) == (
        "visa",
        "4242",
    )
    assert rows["shop2@shop.test"]["state"] == "paid"
    assert rows["shop3@shop.test"]["state"] == "failed"
    assert rows["shop3@shop.test"]["reason"] == "Your card was declined."
    assert rows["shop4@shop.test"]["state"] == "removed"
    assert rows["shop5@shop.test"] is None
    totals = signed_in_client(staff).get("/api/auth/people/cards/").json()
    assert totals == {"on_file": 1, "spots": 20, "taken": 3, "paid": 1, "failed": 1, "paid_usd": 20}


@pytest.mark.usefixtures("offer_on")
def test_remove_card_ends_the_month_frees_the_spot_and_detaches_it_at_stripe(
    stripe: FakeStripe, staff: User
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    page_id = _add_card(api, stripe, chat)
    assert api.post(f"/api/auth/people/{owner.pk}/remove-card/").status_code == 403

    removed = signed_in_client(staff).post(f"/api/auth/people/{owner.pk}/remove-card/")

    assert removed.status_code == 200
    assert removed.json()["card"]["state"] == "removed"
    assert stripe.removed == [f"pm_{page_id}"]
    card = Card.objects.get(user=owner)
    assert card.removed_by == staff
    assert card.removed_at is not None
    limit = _limit(api, chat)
    assert limit["month"] is None
    assert limit["offer"] == CARD_OFFER


@pytest.mark.usefixtures("offer_on")
@pytest.mark.parametrize("stripe_down", [False, True])
def test_a_shop_removes_its_own_card_and_staff_are_mailed(
    stripe: FakeStripe, staff: User, stripe_down: bool
) -> None:
    owner = _shop(1)
    card = _card_on_file(owner)
    stripe.remove_fails = stripe_down
    api = signed_in_client(owner)

    answer = api.post("/api/auth/card/remove/")

    limit = answer.json()["ad_limit"]
    assert (limit["month"], limit["download_open"], limit["offer"]["kind"]) == (None, False, "card")
    assert stripe.removed == ([] if stripe_down else [card.payment_method_id])
    [told] = mail.outbox
    assert told.to == [staff.email]
    assert told.subject == "shop1@shop.test removed its card"
    assert ("Stripe's dashboard" in told.body) is stripe_down
    # Pressed again in another tab: it is off, and nobody is mailed twice.
    assert api.post("/api/auth/card/remove/").status_code == 200
    assert len(mail.outbox) == 1


@pytest.mark.usefixtures("offer_on")
def test_a_shop_cant_remove_a_charged_card_or_one_waiting_for_its_email(
    stripe: FakeStripe, staff: User
) -> None:
    paid, other = _shop(1), _shop(2)
    _card_on_file(paid, paid_at=timezone.now(), payment_id="pi_1")
    waiting = _card_on_file(other)
    Card.objects.filter(pk=waiting.pk).update(user=None, email=other.email)

    refused = signed_in_client(paid).post("/api/auth/card/remove/")
    signed_in_client(other).post("/api/auth/card/remove/")

    assert refused.status_code == 409
    assert "already charged" in refused.json()["detail"]
    waiting.refresh_from_db()
    assert waiting.removed_at is None
    assert stripe.removed == []


@pytest.mark.usefixtures("offer_on")
def test_remove_card_still_removes_when_stripe_fails(stripe: FakeStripe, staff: User) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)
    stripe.remove_fails = True

    removed = signed_in_client(staff).post(f"/api/auth/people/{owner.pk}/remove-card/")

    assert removed.status_code == 200
    assert removed.json()["card"]["state"] == "removed"
    assert "Stripe" in removed.json()["detail"]
    assert _limit(api, chat)["month"] is None


def test_the_payments_module_reads_a_signed_stripe_webhook(settings: Settings) -> None:
    """The one check of the real Stripe library, made offline: a webhook signed with our
    secret names its finished page, and one signed with another secret is refused."""
    import hashlib
    import hmac
    import json
    import time

    settings.STRIPE_SECRET_KEY = "sk_test_fake"
    settings.STRIPE_WEBHOOK_SECRET = "whsec_ours"
    payload = json.dumps(
        {
            "id": "evt_1",
            "object": "event",
            "type": "checkout.session.completed",
            "data": {"object": {"id": "cs_9", "object": "checkout.session"}},
        }
    ).encode()

    def signed(secret: str) -> str:
        at = int(time.time())
        mac = hmac.new(secret.encode(), f"{at}.".encode() + payload, hashlib.sha256)
        return f"t={at},v1={mac.hexdigest()}"

    assert payments.finished_page(payload, signed("whsec_ours")) == "cs_9"
    with pytest.raises(payments.BadSignature):
        payments.finished_page(payload, signed("whsec_theirs"))


@pytest.mark.usefixtures("offer_on")
def test_a_late_webhook_never_brings_a_removed_card_back(stripe: FakeStripe, staff: User) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    started = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    page_id = started.json()["url"].rsplit("/", 1)[1]
    stripe.finish(page_id)
    # A second tab's page finished too, and neither was recorded yet.
    Card.objects.create(
        user=owner,
        stripe_customer_id="cus_1",
        payment_method_id="pm_other",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
    )
    signed_in_client(staff).post(f"/api/auth/people/{owner.pk}/remove-card/")

    assert _webhook(page_id).status_code == 200

    assert not Card.objects.filter(user=owner, removed_at=None).exists()
    assert stripe.removed == ["pm_other", f"pm_{page_id}"]
    assert _limit(api, chat)["month"] is None


@pytest.mark.usefixtures("offer_on")
def test_two_finished_pages_keep_the_first_card_and_take_the_second_off_stripe(
    stripe: FakeStripe,
) -> None:
    owner = shop_owner()
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    first = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    second = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")
    first_id = first.json()["url"].rsplit("/", 1)[1]
    second_id = second.json()["url"].rsplit("/", 1)[1]
    stripe.finish(first_id)
    stripe.finish(second_id)

    assert _webhook(first_id).status_code == 200
    assert _webhook(second_id).status_code == 200

    [card] = Card.objects.filter(user=owner)
    assert card.payment_method_id == f"pm_{first_id}"
    assert stripe.removed == [f"pm_{second_id}"]


@pytest.mark.usefixtures("offer_on")
def test_people_count_month_ads_as_started_and_left(stripe: FakeStripe, staff: User) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    _add_card(api, stripe, chat)
    _use(chat, 4)

    [row] = signed_in_client(staff).get("/api/auth/people/").json()

    assert (row["ads_started"], row["ads_left"]) == (7, 26)


@pytest.mark.usefixtures("offer_on")
def test_a_card_page_stripe_cannot_open_says_try_again(stripe: FakeStripe) -> None:
    api, chat = signed_in_client(), _chat()
    _use(chat, 3)
    stripe.open_fails = True

    refused = api.post("/api/auth/card/", {"session": str(chat.pk)}, format="json")

    assert refused.status_code == 503
    assert refused.json()["detail"] == "Couldn't open the card page. Try again in a minute."
    assert _limit(api, chat)["offer"] == CARD_OFFER


# Adding a card from the Pricing window, with no chat open (ticket #1585).


@pytest.mark.usefixtures("offer_on")
def test_a_card_page_opened_with_no_chat_comes_back_to_the_start_page(
    stripe: FakeStripe,
) -> None:
    api = signed_in_client()
    _use(_chat(), 1)

    started = api.post("/api/auth/card/", {}, format="json")

    assert started.status_code == 201, started.content
    page_id = started.json()["url"].rsplit("/", 1)[1]
    assert stripe.pages[page_id]["success_url"] == "http://testserver/?card=saved"
    assert stripe.pages[page_id]["cancel_url"] == "http://testserver/"
    assert CardPage.objects.get(stripe_id=page_id).session is None
    stripe.finish(page_id)

    back = api.post("/api/auth/card/check/", {}, format="json")

    assert back.status_code == 200, back.content
    assert back.json()["saved_line"] is not None
    limit = back.json()["ad_limit"]
    assert limit == api.get("/api/auth/me/").json()["ad_limit"]
    assert limit["month"]["kind"] == "free_until_launch"
    assert limit["left"] == 32
    assert limit["offer"] is None


@pytest.mark.usefixtures("offer_on")
def test_a_card_page_for_someone_elses_chat_is_still_not_found(stripe: FakeStripe) -> None:
    theirs = _chat(_shop(1))

    refused = signed_in_client().post("/api/auth/card/", {"session": str(theirs.pk)}, format="json")

    assert refused.status_code == 404
    assert stripe.pages == {}


@pytest.mark.usefixtures("offer_on")
def test_staff_cannot_open_a_card_page_with_no_chat(stripe: FakeStripe, staff: User) -> None:
    refused = signed_in_client(staff).post("/api/auth/card/", {}, format="json")

    assert refused.status_code == 403
    assert stripe.pages == {}
