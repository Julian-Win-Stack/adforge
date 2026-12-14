"""Migration 0011 moves a box already saved to the rows Julian approved on Dec 13 2026, and
keeps the headline staff wrote on it."""

import importlib

from accounts import models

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
