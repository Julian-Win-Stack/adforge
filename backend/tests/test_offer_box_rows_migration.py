"""Migration 0011 moves a box already saved to the rows Julian approved on Dec 13 2026, and
keeps the headline staff wrote on it."""

import importlib

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts import models

from .conftest import owners_back

migration = importlib.import_module("accounts.migrations.0011_offer_box_rows")


def test_a_saved_box_keeps_its_own_headline_and_gets_the_new_rows() -> None:
    saved = "First {spots} shops:\n{ads} free video ads until launch day.\nNothing renews."

    moved = migration.with_headline(saved, models.BEFORE_LINES)

    assert moved.split("\n") == ["First {spots} shops:", *models.BEFORE_LINES.split("\n")[1:]]


def test_a_box_with_no_lines_gets_the_new_box_whole() -> None:
    assert migration.with_headline("\n  \n", models.AFTER_LINES) == models.AFTER_LINES


def test_a_box_still_on_the_first_starting_headline_gets_the_new_headline() -> None:
    saved = "Founding shop offer. First {spots} shops only.\n{ads} video ads a month."

    assert migration.with_headline(saved, models.BEFORE_LINES) == models.BEFORE_LINES


# The words saved on the live box on Dec 10 2026 (Julian's own), in the old shape.
LIVE_BEFORE = "\n".join(
    [
        "First {spots} shops:",
        "{ads} free video ads until launch day, in a few weeks. Need more before then? Ask us"
        " and we add more, free.",
        "Then one payment of {price} for {ads} more ads when we launch. That is the whole deal."
        " Nothing renews.",
        "Each ad costs us $7 to $10 in AI to make. That is why only {spots} shops get this.",
        "One video from a creator costs $150 or more.",
        "Fix it until it's right. Fixes are free and never use up your {ads}.",
        "You are not charged today. Your card is charged {price} once, on the day AdForge"
        " launches, and never again without your OK.",
    ]
)


@pytest.mark.django_db(transaction=True)
def test_the_live_box_moves_to_the_new_words_and_keeps_its_other_settings() -> None:
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("accounts", "0010_pay_page")])
        loader = MigrationExecutor(connection).loader
        old = loader.project_state(list(loader.applied_migrations)).apps
        old.get_model("accounts", "OfferSettings").objects.update_or_create(
            pk=1,
            defaults={
                "spots": 5,
                "before_lines": LIVE_BEFORE,
                "after_lines": "First {spots} shops:\nOne payment of {price}.",
                "before_button": "Add your card",
                "after_small_print": "By paying you agree to the {terms}.",
                "saved_line": "Your card is saved. You have {ads} ads, free until launch day.",
            },
        )
        MigrationExecutor(connection).migrate([("accounts", "0011_offer_box_rows")])
    finally:
        MigrationExecutor(connection).migrate(latest)
    owners_back()

    offer = models.OfferSettings.objects.get(pk=1)
    assert offer.before_lines == models.BEFORE_LINES
    assert offer.after_lines == models.AFTER_LINES
    assert offer.before_small_print == models.BEFORE_SMALL_PRINT
    # A machine with no account goes on to the newer starting words (migrations 0015, 0017).
    assert (offer.before_note, offer.after_note) == ("", "")
    assert (offer.before_button_note, offer.after_button_note) == (
        "$0 today. {price} once on launch day. No renewal.",
        "One payment. No renewal.",
    )
    assert offer.spots == 5
    assert offer.after_small_print == models.AFTER_SMALL_PRINT
    assert offer.saved_line == models.OfferSettings().saved_line
