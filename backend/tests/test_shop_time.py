"""The time of day at a shop (outreach/shop_time.py). Its store's page is a fake."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from jobs import page
from outreach import shop_time
from outreach.models import OutreachThread

from .test_to_send import a_thread, mail

__all__ = ["mail"]  # A fixture.

pytestmark = pytest.mark.django_db


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What each site's /meta.json says; any other site can't be read."""
    says: dict[str, Any] = {}

    def download(url: str, **more: Any) -> page.Download:
        if url not in says:
            raise page.PageUnreadable("The site refused.")
        return page.Download(url, json.dumps(says[url]).encode(), "application/json", None)

    monkeypatch.setattr(page, "download", download)
    return says


@pytest.mark.parametrize(
    ("country", "province", "zone"),
    [
        ("US", "California", "America/Los_Angeles"),
        ("US", "New York", "America/New_York"),
        ("US", "North Dakota", "America/Chicago"),
        ("CA", "British Columbia", "America/Vancouver"),
        ("AU", "Western Australia", "Australia/Perth"),
        ("AU", None, "Australia/Sydney"),
        ("HK", None, "Asia/Hong_Kong"),
        ("GB", "England", "Europe/London"),
        ("??", None, ""),
    ],
)
def test_a_store_says_where_it_is(
    store: dict[str, Any], country: str, province: str | None, zone: str
) -> None:
    store["https://oakridge.example/meta.json"] = {"country": country, "province": province}
    assert shop_time._zone(a_thread()) == zone


@pytest.mark.parametrize(
    ("website", "email", "zone"),
    [
        ("lamps.co.uk", "a@gmail.com", "Europe/London"),
        ("lamps.com", "a@lamps.com.au", "Australia/Sydney"),
        ("lamps.co", "a@lamps.io", ""),
        ("lamps.com", "a@lamps.com", ""),
    ],
)
def test_else_its_address_does(store: dict[str, Any], website: str, email: str, zone: str) -> None:
    assert shop_time._zone(a_thread(website=website, shop_email=email)) == zone


def test_it_is_looked_up_once(store: dict[str, Any]) -> None:
    thread = a_thread()
    assert shop_time._zone(thread) == ""
    store["https://oakridge.example/meta.json"] = {"country": "FR"}
    assert shop_time._zone(OutreachThread.objects.get()) == ""


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 30, hour, minute, tzinfo=UTC)


def test_open_from_8_to_5_its_own_time(store: dict[str, Any]) -> None:
    store["https://oakridge.example/meta.json"] = {"country": "US", "province": "California"}
    thread = a_thread()
    asked = [at(15, 59), at(16), at(23, 59), datetime(2026, 12, 31, 1, tzinfo=UTC)]
    assert [shop_time.is_open(thread, now) for now in asked] == [False, True, True, False]


def test_with_no_place_known_the_time_it_last_wrote_decides(store: dict[str, Any]) -> None:
    thread = a_thread()
    thread.messages.filter(sender="shop").update(at=datetime(2026, 12, 28, 23, 30, tzinfo=UTC))
    asked = [at(23), at(23, 40), datetime(2026, 12, 31, 1, 20, tzinfo=UTC), at(1, 40)]
    assert [shop_time.is_open(thread, now) for now in asked] == [False, True, True, False]


def test_a_shop_that_never_wrote_is_taken_for_new_york(store: dict[str, Any]) -> None:
    thread = a_thread()
    thread.messages.filter(sender="shop").delete()
    assert [shop_time.is_open(thread, now) for now in (at(12), at(13))] == [False, True]
