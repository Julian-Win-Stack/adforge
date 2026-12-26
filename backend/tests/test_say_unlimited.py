"""The command that puts "unlimited" on a machine's saved offer and Terms where a shop read the
monthly number (ticket #2110)."""

import importlib
from io import StringIO
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.core.management import call_command

from accounts import founding_offer, models
from accounts.management.commands import say_unlimited
from accounts.models import OfferSettings, TermsVersion

pytestmark = pytest.mark.django_db

# The words a machine can hold, among ones staff wrote.
COUNTED = {
    "before_lines": f"First {{spots}} shops:\n{say_unlimited.BEFORE_ROW}\nMine | {{price}}."
    "\nFixes are free | Fix them as many times as you want, and the fixes don't use up your limit.",
    "after_lines": "Our offer:\nNeed more than {ads}? | Email us and we add more for a small"
    " extra price.\nMine | {price}.",
    "saved_line": "Your card is saved. You have {ads} ads, free until launch day.",
    # The quiet line under the rows, as every machine started with it.
    "before_note": "Why so cheap? Only {spots} shops get this.",
    "after_note": "Why so cheap? Only {spots} shops get this.",
}
COUNTED_TERMS = """# Terms

5.1 The offer. You may generate up to {ads} Ads in each Monthly period, at no charge, until \
Launch Day. Mine.

5.4 What it covers. One period, during which your Account may generate up to {ads} Ads. Mine."""


def counted_machine(terms: str = COUNTED_TERMS, **more: str) -> None:
    pk = founding_offer.current().pk
    OfferSettings.objects.filter(pk=pk).update(**(COUNTED | more))
    TermsVersion.objects.create(number=founding_offer.current_terms().number + 1, text=terms)


def run(*flags: str) -> str:
    out = StringIO()
    call_command("say_unlimited", *flags, stdout=out)
    return out.getvalue()


def everything() -> tuple[list[Any], list[Any]]:
    return list(OfferSettings.objects.values()), list(TermsVersion.objects.values())


def test_a_dry_run_prints_every_change_and_saves_nothing() -> None:
    counted_machine()
    before = everything()

    said = run()

    assert everything() == before
    for field in ("before_lines", "after_lines", "saved_line"):
        text = COUNTED[field]
        assert founding_offer.TEXTS[field][0] in said
        assert text in said
    assert "5.1 The offer. You may generate Ads at no charge until Launch Day" in said
    assert "Left alone" not in said
    assert "Nothing was saved" in said


def test_apply_changes_only_the_count_and_a_second_run_changes_nothing() -> None:
    counted_machine()
    old_terms = founding_offer.current_terms()

    run("--apply")

    offer = founding_offer.current()
    assert offer.before_lines.split("\n") == [
        "First {spots} shops:",
        models.BEFORE_LINES.split("\n")[1],
        "Mine | {price}.",
        "Fixes are free | Fix them as many times as you want.",
    ]
    assert offer.after_lines == "Our offer:\nMine | {price}."
    assert offer.saved_line == OfferSettings().saved_line
    assert offer.ads_a_month == 30
    terms = founding_offer.current_terms()
    assert terms.number == old_terms.number + 1
    assert terms.text.split("\n\n") == [
        "# Terms",
        "5.1 The offer. You may generate Ads at no charge until Launch Day, subject to section"
        " 4.3. Mine.",
        "5.4 What it covers. One period, during which your Account may generate Ads, subject to"
        " section 4.3. Mine.",
    ]
    saved = everything()

    assert "Nothing to change" in run("--apply")

    assert everything() == saved


def test_a_reworded_text_is_left_alone_and_named_while_the_others_change() -> None:
    reworded = {
        "before_lines": "First shops:\nUnlimited videos | Free until we launch.",
        "after_lines": "Our offer:\nOver {ads}? | Just ask.",
    }
    mine = COUNTED_TERMS.replace("your Account may generate up to", "you get")
    counted_machine(mine, **reworded, failed_line="Pay {price} to keep your {ads} ads.")

    said = run("--apply")

    offer = founding_offer.current()
    assert {field: getattr(offer, field) for field in reworded} == reworded
    assert offer.saved_line == OfferSettings().saved_line
    assert "you get {ads} Ads" in founding_offer.current_terms().text
    assert "until Launch Day, subject to section 4.3" in founding_offer.current_terms().text
    for named in ("Lines before launch", "Lines after launch", "Terms 5.4", "after a failed"):
        assert named in said.partition("Left alone")[2]
    assert "Terms 5.1" not in said.partition("Left alone")[2]


@pytest.mark.parametrize(
    "row",
    [
        "Need more than {ads}? | Just ask me.",
        "Need more than 30? | Just ask me.",
        "Lots | You get 30 video ads a month.",
        "30 free ones now | Yes.",
    ],
)
def test_a_row_that_tells_the_number_in_staffs_words_is_kept_and_named(row: str) -> None:
    counted_machine(after_lines=f"Our offer:\n{row}")

    said = run("--apply")

    assert founding_offer.current().after_lines == f"Our offer:\n{row}"
    assert "Lines after launch" in said.partition("Left alone")[2]


def test_a_price_or_days_of_the_same_number_are_not_named() -> None:
    counted_machine(after_lines="Our offer:\n$30 | Money back for 30 days.")

    assert "Lines after launch" not in run().partition("Left alone")[2]


def test_a_new_machine_already_has_the_words() -> None:
    before = everything()
    offer = founding_offer.current()
    assert (offer.before_note, offer.after_note) == ("", "")

    said = run("--apply")

    assert "Nothing to change" in said and "Left alone" not in said
    assert everything() == before
    for field in founding_offer.TEXTS:
        text = founding_offer.as_json(founding_offer.current())["settings"][field]
        assert "{ads}" not in text, field


@pytest.mark.parametrize("in_use", [True, False])
def test_the_migration_moves_only_a_machine_with_no_account(in_use: bool) -> None:
    counted_machine()
    if in_use:
        User.objects.create_user("owner@shop.test")
    migration = importlib.import_module("accounts.migrations.0017_unlimited_words")

    migration.new_machine_starts_with_them(apps, None)

    offer = founding_offer.current()
    for field, counted in COUNTED.items():
        starts = getattr(OfferSettings(), field)
        assert getattr(offer, field) == (counted if in_use else starts), field
