"""The time of day at a shop, for the emails that go by themselves (automatic_follow_up.py). A
Shopify store publishes its address (/meta.json); any other shop is placed by the country its
website or email ends in. A shop neither tells of is written to at the time of day it last wrote."""

import json
from datetime import datetime, timedelta
from functools import cache
from importlib.resources import files
from zoneinfo import ZoneInfo

from django.utils import timezone

from adforge.retry import OutsideServiceDown
from jobs import page

from .models import OutreachMessage, OutreachThread
from .shop_names import is_shared_site, shop_domain

# The shop's own working day (Julian, Dec 28 2026).
OPENS, CLOSES = 8, 17
# With no time zone known: this long from the time of day it last wrote.
_AROUND = timedelta(hours=2)
# For a shop that never wrote: most of them are here.
_USUAL = "America/New_York"

# Countries with more than one time zone, by where most people live.
_LARGE = {
    "AU": "Australia/Sydney",
    "BR": "America/Sao_Paulo",
    "CA": "America/Toronto",
    "ES": "Europe/Madrid",
    "PT": "Europe/Lisbon",
    "RU": "Europe/Moscow",
    "UA": "Europe/Kyiv",
    "US": "America/New_York",
}
# States and provinces with another time than their country's above, as Shopify names them.
_REGIONS = {
    ("US", zone): names
    for zone, names in {
        "America/Chicago": "Alabama Arkansas Illinois Iowa Kansas Louisiana Minnesota Mississippi "
        "Missouri Nebraska North_Dakota Oklahoma South_Dakota Tennessee Texas Wisconsin",
        "America/Denver": "Colorado Idaho Montana New_Mexico Utah Wyoming",
        "America/Phoenix": "Arizona",
        "America/Los_Angeles": "California Nevada Oregon Washington",
        "America/Anchorage": "Alaska",
        "Pacific/Honolulu": "Hawaii",
    }.items()
} | {
    ("CA", "America/Vancouver"): "British_Columbia",
    ("CA", "America/Edmonton"): "Alberta",
    ("CA", "America/Regina"): "Saskatchewan",
    ("CA", "America/Winnipeg"): "Manitoba",
    ("CA", "America/Halifax"): "Nova_Scotia New_Brunswick Prince_Edward_Island",
    ("CA", "America/St_Johns"): "Newfoundland Newfoundland_and_Labrador",
    ("AU", "Australia/Perth"): "Western_Australia",
    ("AU", "Australia/Adelaide"): "South_Australia",
    ("AU", "Australia/Brisbane"): "Queensland",
    ("AU", "Australia/Darwin"): "Northern_Territory",
}
_ZONE_OF_REGION = {
    (country, name.replace("_", " ").lower()): zone
    for (country, zone), names in _REGIONS.items()
    for name in names.split()
}

# Country endings that shops anywhere use for their looks.
_NOT_A_PLACE = frozenset(
    "ac ag ai am bz cc cf co cx fm ga gg gl gq im io la li ly me ml ms mu nu pw sc sh so st su tk "
    "to tv vc vg ws".split()
)


def is_open(thread: OutreachThread, now: datetime) -> bool:
    """Whether now is a fine time to write to this shop."""
    zone = _zone(thread)
    if not zone:
        wrote = _last_wrote(thread)
        if wrote is not None:
            return (now - wrote) % timedelta(days=1) < _AROUND
        zone = _USUAL
    return OPENS <= now.astimezone(ZoneInfo(zone)).hour < CLOSES


def _zone(thread: OutreachThread) -> str:
    """The shop's time zone, looked up once; blank when nothing tells."""
    if thread.time_zone_looked_at is None:
        thread.time_zone = _from_store(thread) or _from_ending(thread)
        thread.time_zone_looked_at = timezone.now()
        thread.save(update_fields=["time_zone", "time_zone_looked_at"])
    return thread.time_zone


def _last_wrote(thread: OutreachThread) -> datetime | None:
    wrote = OutreachMessage.objects.filter(
        thread__shop_email__iexact=thread.shop_email, sender=OutreachMessage.Sender.SHOP
    ).exclude(pile=OutreachThread.Pile.MACHINE)
    return wrote.order_by("at").values_list("at", flat=True).last()


def _from_store(thread: OutreachThread) -> str:
    site = thread.website or shop_domain(thread.shop_email)
    if not site or is_shared_site(site):
        return ""
    try:
        found = page.download(
            f"https://{site}/meta.json", max_bytes=200_000, what="store's address", retry_delays=()
        )
        said = json.loads(found.content)
    except page.PageUnreadable, OutsideServiceDown, ValueError:
        return ""
    if not isinstance(said, dict):
        return ""
    country, region = str(said.get("country") or ""), str(said.get("province") or "")
    return _ZONE_OF_REGION.get((country, region.lower())) or _zone_of_country(country)


def _from_ending(thread: OutreachThread) -> str:
    for address in (thread.website, thread.shop_email):
        ending = address.rpartition(".")[2].lower()
        if ending not in _NOT_A_PLACE and (
            zone := _zone_of_country("GB" if ending == "uk" else ending.upper())
        ):
            return zone
    return ""


def _zone_of_country(country: str) -> str:
    return _LARGE.get(country) or _first_zones().get(country, "")


@cache
def _first_zones() -> dict[str, str]:
    """Each country's time zone, from the time zone database's own list."""
    lines = (files("tzdata") / "zoneinfo" / "zone.tab").read_text().splitlines()
    zones: dict[str, str] = {}
    for line in lines:
        if not line.startswith("#"):
            country, _, zone = line.split("\t")[:3]
            zones.setdefault(country, zone)
    return zones
