"""The Producer keeps the example end card, and hears which of its parts a drawn card left out."""

from decimal import Decimal

import pytest

from jobs import end_card_example
from jobs.end_card_example import ExampleParts, left_out, left_out_line
from jobs.words_page import ReviewRecord

FULL = ExampleParts(
    name="Aster Carry Case",
    price="$32.00",
    prices=(frozenset({Decimal("32.00")}), frozenset()),
    fact=True,
    rating=True,
    website="everyday-case.example",
    logo="shop-logo.png",
)
HTML_WITH_LOGO = '<img class="card-logo" src="shop-logo.png" alt="">'
WHOLE_CARD = (
    "Aster Carry Case Water-resistant shell $32.00 4.7/5 · 23 reviews Shop now "
    "everyday-case.example"
)


def _review(*card_text: str, product_picture: bool = True) -> ReviewRecord:
    return {
        "product_picture": product_picture,
        "card_text": card_text,
        "scenes_without_text": (),
        "text_without_entrance": (),
    }


def test_the_note_with_the_example_says_keep_it_and_change_only_what_the_owner_asked() -> None:
    note = end_card_example.EXAMPLE_NOTE
    assert "as it is" in note
    assert "only when the owner asked" in note and "only that part" in note
    assert "freely" not in note and "discard" not in note


def test_a_card_missing_the_price_and_shop_now_names_both() -> None:
    review = _review("Aster Carry Case", "Aster Carry Case Water-resistant shell")
    missing = left_out(FULL, review, HTML_WITH_LOGO + "everyday-case.example")
    assert missing == ["the price", "the Shop now button", "the website"]
    line = left_out_line(missing)
    assert line == (
        "Your end card left out the price, the Shop now button and the website, which the "
        "example card has. Put them back unless the owner asked to remove them."
    )


def test_a_card_with_every_example_part_names_nothing() -> None:
    review = _review("ASTER carry case", WHOLE_CARD.upper())
    assert left_out(FULL, review, HTML_WITH_LOGO) == []


def test_the_fact_line_and_rating_count_as_kept_when_any_other_line_shows() -> None:
    review = _review("Aster Carry Case Made for daily trips $32.00 Shop now everyday-case.example")
    assert left_out(FULL, review, HTML_WITH_LOGO) == []


@pytest.mark.parametrize(
    "card",
    [
        "Aster Carry Case 32.00 USD Shop now everyday-case.example",
        "Aster Carry Case From $32.00 20% off Shop now www.everyday-case.example",
    ],
)
def test_a_card_without_any_other_line_names_the_fact_line_and_the_rating(card: str) -> None:
    review = _review(card)
    assert left_out(FULL, review, HTML_WITH_LOGO) == ["the fact line", "the rating"]


def test_the_logo_and_product_photo_are_named_when_missing() -> None:
    review = _review(WHOLE_CARD, product_picture=False)
    assert left_out(FULL, review, "<section></section>") == ["the shop logo", "the product photo"]
    assert left_out_line(["the shop logo"]) == (
        "Your end card left out the shop logo, which the example card has. Put it back "
        "unless the owner asked to remove it."
    )


def test_a_part_the_example_did_not_have_is_never_named() -> None:
    bare = ExampleParts(
        name="Aster Carry Case",
        price="",
        prices=(frozenset(), frozenset()),
        fact=False,
        rating=False,
        website="everyday-case.example",
        logo="",
    )
    review = _review("Aster Carry Case Shop now everyday-case.example")
    assert left_out(bare, review, "") == []
