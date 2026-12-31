"""The command that puts the "charged once, no renewal" words on a machine's saved offer and
Terms (ticket #2090)."""

import importlib
from io import StringIO
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command

from accounts import founding_offer, models
from accounts.management.commands import say_charged_once
from accounts.models import OfferSettings, TermsVersion

pytestmark = pytest.mark.django_db

# The monthly words a machine can hold, among rows staff wrote.
MONTHLY = {
    "before_lines": "First {spots} shops:\nUnlimited videos | Free until we launch.\n"
    "Then {price} a month | We charge your card {price} a month. Cancel anytime by emailing us.\n"
    "Money back for 14 days | You get your {price} back.",
    "before_button_note": "You are not charged today.",
    "before_small_print": "Your card is charged {price} a month until you cancel. {terms}",
    "after_lines": "Our offer:\n$20 a month | Cancel anytime.\nOne more row | Mine, {price}.",
    "after_button_note": "",
    "after_small_print": "By paying you agree to the {terms}.",
    "receipt_body": "We charged {price}.",
    **say_charged_once.FIRST_WORDS,
}
MONTHLY_TERMS = """# Terms

4.3 To protect the Service, we apply limits.

## 5. Fees

5.1 The offer. Up to {ads} Ads.

5.2 Authorization to charge. {price} (the "Monthly Charge") on Launch Day and
at the start of each later Monthly period, until you cancel.

5.3 Launch Day. You get a receipt when each Monthly Charge is made.

5.4 What it covers. Each Monthly Charge pays for one Monthly period.

5.5 Renewal and cancelling. Your plan renews each Monthly period until you cancel.

5.6 Refunds. Mine.

5.7 Your card. Removed before the first Monthly Charge, you pay nothing.

5.8 Accounts opened later. The price is charged each Monthly period. Sections 5.5 and 5.6 apply.

## 7. Output

7.1 You own the Ads, my way.

7.2 Output may contain errors."""


def monthly_machine(terms: str = MONTHLY_TERMS, **more: str) -> OfferSettings:
    pk = founding_offer.current().pk
    OfferSettings.objects.filter(pk=pk).update(spots=7, **(MONTHLY | more))
    TermsVersion.objects.create(number=founding_offer.current_terms().number + 1, text=terms)
    return founding_offer.current()


def run(*flags: str) -> str:
    out = StringIO()
    call_command("say_charged_once", *flags, stdout=out)
    return out.getvalue()


def everything() -> tuple[list[Any], list[Any]]:
    return list(OfferSettings.objects.values()), list(TermsVersion.objects.values())


def test_a_dry_run_prints_every_change_and_saves_nothing() -> None:
    monthly_machine()
    before = everything()

    said = run()

    assert everything() == before
    for field in MONTHLY:
        assert founding_offer.TEXTS[field][0] in said
        assert MONTHLY[field] in said
    assert "5.5 No renewal." in said and "4.4 Downloading." in said
    assert "Nothing was saved" in said


def test_apply_changes_only_the_charge_and_a_second_run_changes_nothing() -> None:
    monthly_machine()
    old_terms = founding_offer.current_terms()

    run("--apply")

    offer = founding_offer.current()
    before = models.BEFORE_LINES.split("\n")
    after = models.AFTER_LINES.split("\n")
    assert offer.before_lines.split("\n") == [
        "First {spots} shops:",
        "Unlimited videos | Free until we launch.",
        before[3],
        "Money back for 14 days | You get your {price} back.",
    ]
    assert before[3].startswith("{price} once for one month")
    assert offer.after_lines.split("\n") == [
        "Our offer:",
        after[1],
        "One more row | Mine, {price}.",
    ]
    assert offer.before_small_print == models.BEFORE_SMALL_PRINT
    assert offer.after_small_print == models.AFTER_SMALL_PRINT
    assert offer.receipt_body == models.RECEIPT_BODY
    assert offer.before_button_note == OfferSettings().before_button_note
    assert offer.after_button_note == "One payment. No renewal."
    assert (offer.failed_line, offer.failed_body) == (
        OfferSettings().failed_line,
        models.FAILED_BODY,
    )
    assert offer.spots == 7
    # A quiet line staff emptied stays empty.
    assert (offer.before_note, offer.after_note) == ("", "")
    terms = founding_offer.current_terms()
    assert terms.number == old_terms.number + 1
    old_terms.refresh_from_db()
    assert old_terms.text == MONTHLY_TERMS
    new = say_charged_once.PARAGRAPHS
    starting = founding_offer.STARTING_TERMS.read_text().split("\n\n")
    [downloading] = [each for each in starting if each.startswith("4.4 ")]
    assert terms.text.split("\n\n") == [
        "# Terms",
        "4.3 To protect the Service, we apply limits.",
        downloading,
        "## 5. Fees",
        "5.1 The offer. Up to {ads} Ads.",
        new["5.2"],
        "5.3 Launch Day. You get a receipt when the Monthly Charge is made.",
        "5.4 What it covers. The Monthly Charge pays for one Monthly period.",
        new["5.5"],
        "5.6 Refunds. Mine.",
        "5.7 Your card. Removed before the Monthly Charge, you pay nothing.",
        new["5.8"],
        "## 7. Output",
        "7.1 You own the Ads, my way. Downloading an Ad is subject to section 4.4.",
        "7.2 Output may contain errors.",
    ]
    saved = everything()

    assert "Nothing to change" in run("--apply")

    assert everything() == saved


def test_words_staff_put_after_the_downloading_sentence_and_in_a_failed_charge_stay() -> None:
    owning = "7.1 You own the Ads, my way."
    said = f"{owning} {say_charged_once.SUBJECT_TO} And mine."
    monthly_machine(MONTHLY_TERMS.replace(owning, said), failed_line="Mine, {price}.")

    run("--apply")

    assert said in founding_offer.current_terms().text
    assert founding_offer.current_terms().text.count(say_charged_once.SUBJECT_TO) == 1
    assert founding_offer.current().failed_line == "Mine, {price}."


@pytest.mark.parametrize("in_use", [True, False])
def test_the_migration_moves_only_a_machine_with_no_account(in_use: bool) -> None:
    monthly_machine()
    if in_use:
        User.objects.create_user("owner@shop.test")
    migration = importlib.import_module("accounts.migrations.0015_charged_once_words")

    migration.new_machine_starts_with_them(apps, None)

    offer = founding_offer.current()
    for field, monthly in MONTHLY.items():
        starts = getattr(OfferSettings(), field)
        assert getattr(offer, field) == (monthly if in_use else starts), field


def test_a_new_machine_already_has_the_words() -> None:
    before = everything()

    assert "Nothing to change" in run("--apply")

    assert everything() == before


@pytest.mark.parametrize(
    ("changed", "says"),
    [
        ({"terms": MONTHLY_TERMS.replace("5.5 Renewal", "Renewal")}, "0 paragraphs 5.5"),
        ({"terms": MONTHLY_TERMS + "\n\n5.8 Again."}, "2 paragraphs 5.8"),
        ({"terms": MONTHLY_TERMS + "\n\n4.4 Something else."}, "a paragraph 4.4 already"),
        ({"terms": MONTHLY_TERMS.replace("each Monthly Charge", "it")}, "Terms 5.3: found"),
        ({"after_lines": "Our offer:\nFree | For now."}, "Lines after launch: found 0 rows"),
        (
            {"before_lines": "Offer:\n{price} a month | Yes.\nOr $200 a year | No."},
            "Lines before launch: found 2 rows",
        ),
        (
            {"after_lines": "Offer:\nWorth $150 a video | Free.\nThen | {price} a month."},
            "Lines after launch: another row tells a repeating charge",
        ),
        (
            {
                "terms": MONTHLY_TERMS.replace(
                    "5.5 Renewal", "5.5 Renewal. Press Remove my card in the Service"
                )
            },
            "newer words",
        ),
        (
            {
                "terms": founding_offer.STARTING_TERMS.read_text().replace(
                    "5.5 No sub", "5.5 My sub"
                )
            },
            "only 5.2, 5.8 are as they started",
        ),
    ],
)
def test_a_text_it_cannot_place_changes_nothing_and_is_named(
    changed: dict[str, str], says: str
) -> None:
    monthly_machine(**changed)
    before = everything()

    with pytest.raises(CommandError, match=says):
        run("--apply")

    assert everything() == before
