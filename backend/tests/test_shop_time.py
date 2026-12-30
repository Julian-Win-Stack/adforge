"""The time of day at a shop (outreach/shop_time.py). Its store's page is a fake."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from django.utils import timezone

from adforge.retry import OutsideServiceDown
from jobs import page
from outreach import shop_time
from outreach.models import OutreachThread

from .test_to_send import NOW, a_thread, mail

__all__ = ["mail"]  # A fixture.

pytestmark = pytest.mark.django_db


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What each site's /meta.json says; any other site can't be read."""
    says: dict[str, Any] = {}

    def download(url: str, **more: Any) -> page.Download:
        if says.get(url) == "down":
            raise OutsideServiceDown("503")
        if says.get(url) == "odd":
            raise httpx.InvalidURL("Not a host")
        if url not in says:
            raise page.PageUnreadable("The site refused.")
        return page.Download(url, json.dumps(says[url]).encode(), "application/json", None)

    monkeypatch.setattr(page, "download", download)
    return says


def zone_of(thread: OutreachThread) -> str:
    shop_time.is_open(thread, NOW)
    return thread.time_zone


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
    assert zone_of(a_thread()) == zone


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
    assert zone_of(a_thread(website=website, shop_email=email)) == zone


def test_it_is_looked_up_once(store: dict[str, Any]) -> None:
    thread = a_thread()
    assert zone_of(thread) == ""
    store["https://oakridge.example/meta.json"] = {"country": "FR"}
    assert zone_of(OutreachThread.objects.get()) == ""


def test_a_store_that_is_down_is_asked_again_and_then_its_address_decides(
    store: dict[str, Any],
) -> None:
    store["https://lamps.ca/meta.json"] = "down"
    thread = a_thread(website="lamps.ca", shop_email="a@lamps.ca")

    def an_hour_later() -> bool:
        OutreachThread.objects.update(time_zone_looked_at=timezone.now() - timedelta(minutes=61))
        thread.refresh_from_db()
        return shop_time.is_open(thread, at(18))

    assert not shop_time.is_open(thread, at(18)) and thread.time_zone == ""
    assert not an_hour_later()
    assert an_hour_later() and thread.time_zone == "America/Toronto"

    # Asked no more than once an hour, and what it says wins once it is up again.
    OutreachThread.objects.update(time_zone="", time_zone_tries=1, time_zone_looked_at=NOW)
    store["https://lamps.ca/meta.json"] = {"country": "CA", "province": "British Columbia"}
    thread.refresh_from_db()
    assert not shop_time.is_open(thread, at(18))
    assert an_hour_later() and thread.time_zone == "America/Vancouver"


def test_a_site_that_is_no_address_is_like_one_that_says_nothing(store: dict[str, Any]) -> None:
    store["https://lamps.de/meta.json"] = "odd"
    assert zone_of(a_thread(website="lamps.de")) == "Europe/Berlin"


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


def test_whether_it_opens_again_before_the_day_ends(store: dict[str, Any]) -> None:
    store["https://oakridge.example/meta.json"] = {"country": "US", "province": "California"}
    thread = a_thread()  # Open from 16:00 to 1:00 UTC.
    assert shop_time.opens_between(thread, at(8), at(17))
    assert not shop_time.opens_between(thread, at(8), at(16))
    assert not shop_time.opens_between(thread, at(1), at(8))
    assert not shop_time.opens_between(thread, at(17), at(16))


def test_a_shop_that_never_wrote_is_taken_for_new_york(store: dict[str, Any]) -> None:
    thread = a_thread()
    thread.messages.filter(sender="shop").delete()
    assert [shop_time.is_open(thread, now) for now in (at(12), at(13))] == [False, True]
