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
        note = snapshot.split(GIFT_SEASON_WORDS, 1)[1]
        assert "until December 24" in note
        assert "gift moment" in note
        assert "Make the gift idea your pick whenever people often give" in note
        assert "say in pick_why why the gift idea is not the pick" in note
        packaging = note.split("wrapped by the giver", 1)[0]
        assert "shop's own" in packaging and "delivery" in packaging
        assert "only when the page states" in packaging
        assert "only from a photo" in packaging
        assert "wrapped by the giver" in note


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
