"""The founding offer's settings, edited by staff on the Offer page, and the public Terms
page (spec #1544, ticket #1545). Nothing is offered to shops yet."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import founding_offer
from accounts.models import Card, OfferSettings, TermsVersion

from .conftest import shop_owner, signed_in_client

pytestmark = pytest.mark.django_db

STARTING_TERMS = (
    (Path(__file__).parent.parent / "accounts" / "starting_terms.md").read_text().rstrip("\n")
)

# The box Julian approved on Dec 13 2026: a headline, then rows of "lead | detail".
APPROVED_LINES = [
    "First 20 shops:",
    "Unlimited free video ads now | Free until the day we launch, in a few weeks.",
    "$20 once. No renewal. | We charge your card $20 once, on the day we launch, for one month of"
    " unlimited videos. You pay again only if you buy another month in the app.",
    "Fixes to your ads are free | You can fix the ads you created as many times as you want.",
    "Money back for 14 days | We email you on the day we launch and charge your card. Not"
    " happy? Email us within 14 days and you get your $20 back.",
]


def staff() -> APIClient:
    return signed_in_client(
        User.objects.create_user(username="julian@adforge.test", email="j@a.test", is_staff=True)
    )


def read(client: APIClient) -> dict[str, Any]:
    answer = client.get("/api/auth/offer/")
    assert answer.status_code == 200, answer.content
    body: dict[str, Any] = answer.json()
    return body


def save(client: APIClient, **changes: Any) -> Any:
    return client.put("/api/auth/offer/", {**read(client)["settings"], **changes}, format="json")


def public_terms() -> dict[str, Any]:
    answer = APIClient().get("/api/auth/terms/")
    assert answer.status_code == 200, answer.content
    body: dict[str, Any] = answer.json()
    return body


def filled(text: str) -> str:
    return founding_offer.fill(text, founding_offer.current())


def test_a_fresh_database_has_the_starting_offer_and_terms_version_1() -> None:
    body = read(staff())

    settings = body["settings"]
    assert (settings["ads_a_month"], settings["price"], settings["spots"]) == (30, 20, 20)
    assert [filled(line) for line in settings["before_lines"].split("\n")] == APPROVED_LINES
    assert settings["before_button"] == "Add your card"
    assert filled(settings["before_small_print"]) == (
        "Your card is charged $20 once, on the day AdForge launches, and never again unless"
        " you buy another month. By adding your card you agree to the {terms}."
    )
    assert (settings["before_note"], settings["after_note"]) == ("", "")
    assert settings["before_button_note"] == "$0 today. {price} once on launch day. No renewal."
    assert settings["after_button_note"] == "One payment. No renewal."
    assert settings["after_button"] == "Pay {price}"
    assert settings["receipt_subject"] == "Your AdForge receipt"
    assert settings["terms"] == STARTING_TERMS
    assert body["terms_version"] == 1
    assert body["launched_at"] is None
    assert body["free_ads"] == 1
    assert TermsVersion.objects.get().text == STARTING_TERMS


def test_only_staff_read_or_save_the_offer() -> None:
    shop = signed_in_client(User.objects.create_user(username="shop@shop.test"))
    stranger = APIClient()
    for client in (shop, stranger):
        assert client.get("/api/auth/offer/").status_code in (401, 403)
        refused = client.put("/api/auth/offer/", {"price": 1}, format="json")
        assert refused.status_code in (401, 403)
    assert OfferSettings.objects.get().price == 20


def test_a_saved_change_is_live_on_the_very_next_request() -> None:
    client = staff()
    lines = "Founding offer.\nOnly {spots} spots."

    saved = save(client, before_lines=lines, before_button="Save my card", spots=12)

    assert saved.status_code == 200, saved.content
    settings = read(client)["settings"]
    assert settings["before_lines"] == lines
    assert settings["before_button"] == "Save my card"
    assert settings["spots"] == 12
    assert filled(settings["before_lines"]) == "Founding offer.\nOnly 12 spots."


def test_a_new_price_fills_every_price_in_the_boxes_and_the_terms() -> None:
    client = staff()

    assert save(client, price=25).status_code == 200

    settings = read(client)["settings"]
    assert settings["after_button"] == "Pay {price}"  # the text itself is untouched
    assert filled(settings["after_button"]) == "Pay $25"
    assert "$25 once. No renewal. |" in filled(settings["before_lines"])
    terms = public_terms()["text"]
    assert "a single payment of $25 (the" in terms
    assert "{price}" not in terms and "$20" not in terms


def test_an_unknown_placeholder_is_refused_with_its_field_and_nothing_is_saved() -> None:
    client = staff()

    refused = save(client, after_button="Pay {pirce}", price=30)

    assert refused.status_code == 400
    detail = refused.json()["detail"]
    assert "{pirce}" in detail and "Button after launch" in detail
    assert refused.json()["field"] == "after_button"
    settings = read(client)["settings"]
    assert (settings["after_button"], settings["price"]) == ("Pay {price}", 20)


def test_a_placeholder_only_works_where_it_belongs() -> None:
    client = staff()

    refused = save(client, before_button="Agree to the {terms}")

    assert refused.status_code == 400
    assert "{terms}" in refused.json()["detail"]
    assert save(client, receipt_body="Yours until {month_end}.").status_code == 200
    assert save(client, failed_body="Pay here: {link}").status_code == 200


@pytest.mark.parametrize("bad", [0, -3, 2.5, "ten", "", None, True])
def test_a_number_must_be_a_whole_number_above_0(bad: Any) -> None:
    client = staff()

    refused = save(client, ads_a_month=bad)

    assert refused.status_code == 400
    assert "Ads a month" in refused.json()["detail"]
    assert read(client)["settings"]["ads_a_month"] == 30


def test_a_text_box_cannot_be_left_empty() -> None:
    client = staff()

    refused = save(client, before_button="   ")

    assert refused.status_code == 400
    assert "Button before launch" in refused.json()["detail"]


def test_the_quiet_note_and_the_words_beside_the_button_may_be_left_empty() -> None:
    client = staff()

    assert save(client, before_note="  ", after_button_note="").status_code == 200

    settings = read(client)["settings"]
    assert (settings["before_note"], settings["after_button_note"]) == ("", "")
    refused = save(client, after_note="Only {spotz} shops.")
    assert refused.status_code == 400
    assert refused.json()["field"] == "after_note"
    assert "Quiet line after launch" in refused.json()["detail"]


FOUNDER_LINE = "Hi, I'm Julian. I build AdForge by myself."


@pytest.fixture
def offer_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(days=90)).isoformat()
    settings.STRIPE_SECRET_KEY = "sk_test_fake"


def box() -> dict[str, Any]:
    found = founding_offer.offer_for(shop_owner())
    assert found is not None
    return found


@pytest.mark.usefixtures("offer_on")
def test_the_box_opens_with_julians_note_before_and_after_launch() -> None:
    founding_offer.save({"price": 25}, None)

    before = box()

    assert before["kind"] == "card"
    assert before["founder_note"].split("\n") == [
        FOUNDER_LINE,
        "I need 10 paying shops to get into a startup program. Will you be one? Add your card"
        " and I work for you: I fix what is wrong in your ads, and I build what your shop asks"
        " for. If $25 is a problem for you, email me at hello@adforge.media and I will give you"
        " a discount.",
    ]
    OfferSettings.objects.update(launched_at=timezone.now())

    after = box()

    assert after["kind"] == "pay"
    assert after["founder_note"] == before["founder_note"].replace("Add your card", "Pay $25")


@pytest.mark.usefixtures("offer_on")
def test_a_failed_charge_has_no_founder_note() -> None:
    Card.objects.create(
        user=shop_owner(),
        stripe_customer_id="cus_1",
        payment_method_id="pm_1",
        terms_version=founding_offer.current_terms(),
        price=20,
        ads_a_month=30,
        failed_at=timezone.now(),
    )

    assert (box()["kind"], box()["founder_note"]) == ("retry", "")


@pytest.mark.usefixtures("offer_on")
def test_the_founder_note_may_be_left_empty_and_its_placeholders_are_checked() -> None:
    founding_offer.save({"before_founder_note": " \n ", "after_founder_note": ""}, None)

    assert box()["founder_note"] == ""
    founding_offer.save({"before_founder_note": "Only {spots} shops."}, None)
    assert box()["founder_note"] == "Only 20 shops."
    with pytest.raises(founding_offer.Refused) as refused:
        founding_offer.save({"before_founder_note": "Only {spotz} shops."}, None)
    assert refused.value.field == "before_founder_note"
    assert "Your note before launch" in refused.value.sentence


def test_a_changed_terms_text_makes_a_new_version_and_keeps_the_old_one() -> None:
    client = staff()
    first = TermsVersion.objects.get()

    assert save(client, price=21).status_code == 200  # terms untouched
    assert TermsVersion.objects.count() == 1

    new_text = STARTING_TERMS + "\n\n## 18. Law\n\nThe law of somewhere applies."
    assert save(client, terms=new_text).status_code == 200

    body = read(client)
    assert body["terms_version"] == 2
    assert body["settings"]["terms"] == new_text
    kept = TermsVersion.objects.get(pk=first.pk)
    assert (kept.number, kept.text, kept.saved_at) == (1, STARTING_TERMS, first.saved_at)
    assert founding_offer.current_terms().number == 2
    assert public_terms()["text"].endswith("The law of somewhere applies.")


def test_the_terms_open_signed_out_with_their_last_updated_time() -> None:
    body = public_terms()

    assert body["text"].startswith("# AdForge Terms of Service")
    assert "first 20 Accounts" in body["text"]
    assert "receive 1 Ad at no charge" in body["text"]
    assert body["updated_at"] == TermsVersion.objects.get().saved_at.isoformat().replace(
        "+00:00", "Z"
    )


def test_settings_and_terms_come_back_if_the_rows_are_gone() -> None:
    # A test that flushes the database leaves no rows behind; reading makes them again.
    OfferSettings.objects.all().delete()
    TermsVersion.objects.all().delete()

    assert founding_offer.current().ads_a_month == 30
    assert founding_offer.current_terms().text == STARTING_TERMS


def test_fill_puts_in_each_number_and_leaves_other_braces_alone() -> None:
    offer = founding_offer.current()

    text = "{ads} ads, {price}, {spots} spots, {free_ads} free, {month_end}, {terms}, {x"
    assert founding_offer.fill(text, offer, month_end="Jan 9") == (
        "30 ads, $20, 20 spots, 1 free, Jan 9, {terms}, {x"
    )


def test_a_terms_save_from_an_out_of_date_page_is_refused() -> None:
    client = staff()
    newer = STARTING_TERMS + "\n\nA newer line."
    assert (
        client.put(
            "/api/auth/offer/", {"terms": newer, "terms_version": 1}, format="json"
        ).status_code
        == 200
    )

    stale = client.put(
        "/api/auth/offer/", {"terms": STARTING_TERMS, "terms_version": 1}, format="json"
    )

    assert stale.status_code == 400
    assert stale.json()["field"] == "terms"
    assert "Reload" in stale.json()["detail"]
    assert founding_offer.current_terms().text == newer
    assert TermsVersion.objects.count() == 2


def test_saving_only_some_fields_leaves_the_others_as_they_are() -> None:
    client = staff()
    assert client.put("/api/auth/offer/", {"spots": 12}, format="json").status_code == 200
    assert client.put("/api/auth/offer/", {"price": 25}, format="json").status_code == 200

    settings = read(client)["settings"]
    assert (settings["spots"], settings["price"]) == (12, 25)


def test_a_new_number_moves_the_terms_last_updated_time() -> None:
    client = staff()
    before = public_terms()["updated_at"]

    assert client.put("/api/auth/offer/", {"price": 25}, format="json").status_code == 200
    assert client.put("/api/auth/offer/", {"before_button": "Go"}, format="json").status_code == 200

    after = public_terms()["updated_at"]
    changed = OfferSettings.objects.get().numbers_changed_at
    assert changed is not None
    assert after > before
    assert after == changed.isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("bad", [10**12, "²"])
def test_a_number_too_big_or_odd_is_refused_not_an_error(bad: Any) -> None:
    refused = staff().put("/api/auth/offer/", {"spots": bad}, format="json")

    assert refused.status_code == 400
    assert "Spots" in refused.json()["detail"]


@pytest.mark.parametrize("text", ["Pay { price }", "Pay {price", "Pay price}"])
def test_a_stray_brace_is_refused_so_shops_never_see_one(text: str) -> None:
    refused = staff().put("/api/auth/offer/", {"after_button": text}, format="json")

    assert refused.status_code == 400
    assert "Button after launch" in refused.json()["detail"]


def test_a_too_long_text_and_a_body_that_is_not_fields_are_refused() -> None:
    client = staff()

    long = client.put("/api/auth/offer/", {"before_button": "x" * 201}, format="json")
    odd = client.put("/api/auth/offer/", ["price"], format="json")

    assert long.status_code == 400 and "too long" in long.json()["detail"]
    assert odd.status_code == 400
