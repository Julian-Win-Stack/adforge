"""The gift season (spec #1176): in season the Producer is told, every turn, to offer a gift
idea on its Ideas card; out of season its input is unchanged. Model services faked."""

import datetime

import pytest
from django.utils import timezone

from agents import gift_season
from gateway.fake import turn

from .conftest import READABLE, ScriptedProducer, handoffs

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

GIFT_SEASON_WORDS = "Gift season:"


def _snapshots_on(
    day: datetime.date,
    producer: ScriptedProducer,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: day)
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(says="I read your page."),
    )
    return [received["snapshot"] for received in handoffs("produce")]


@pytest.mark.parametrize("day", ["2026-11-01", "2026-12-04", "2026-12-24"])
def test_in_the_christmas_season_the_producer_is_told_every_turn_to_offer_a_gift_idea(
    day: str,
    producer: ScriptedProducer,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshots = _snapshots_on(
        datetime.date.fromisoformat(day), producer, product_page_url, monkeypatch
    )

    assert len(snapshots) == 2
    for snapshot in snapshots:
        assert f"Today: {day}" in snapshot
        note = snapshot.split(GIFT_SEASON_WORDS, 1)[1].partition("\n")[0]
        assert "until December 24" in note
        assert (
            "make one of the three ideas a gift idea when people give this kind of product "
            "as a present" in note
        )
        assert "a present from one person to another" in note
        assert "What happens in it is yours to choose" in note
        assert "The gift idea is one option among the three" in note
        assert "recommend the idea that shows what is special about this item best" in note
        assert (
            "Leave the gift idea out only when nobody would give this product as a present "
            "or the shop owner asked for other ideas, and say why in one line" in note
        )
        assert (
            "the shop's own gift box, wrap or note, or a delivery-before-Christmas date, "
            "only when the page states it" in note
        )
        assert "show the shop's own packaging only from a photo of it" in note
        assert (
            "wrapped by the giver, a plain parcel or gift box in seasonal wrap with no "
            "shop name, logo or printing, and can always be shown" in note
        )
        for removed in (
            "someone gives",
            "a person they love",
            "opens, wears or uses",
            "your pick",
            "is not the pick",
            "The shop owner's ask wins",
        ):
            assert removed not in note


@pytest.mark.parametrize("day", ["2026-10-31", "2026-12-25", "2027-03-10"])
def test_out_of_season_the_producer_hears_nothing_about_gifts(
    day: str,
    producer: ScriptedProducer,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshots = _snapshots_on(
        datetime.date.fromisoformat(day), producer, product_page_url, monkeypatch
    )

    assert len(snapshots) == 2
    for snapshot in snapshots:
        assert f"Today: {day}" in snapshot
        assert "gift" not in snapshot.lower()


@pytest.mark.parametrize(
    ("day", "in_season"),
    [
        ("2026-10-31", False),
        ("2026-11-01", True),
        ("2026-12-24", True),
        ("2026-12-25", False),
        ("2027-01-01", False),
    ],
)
def test_the_christmas_season_runs_from_november_1_to_december_24(
    day: str, in_season: bool
) -> None:
    assert bool(gift_season.note_for(datetime.date.fromisoformat(day))) is in_season
