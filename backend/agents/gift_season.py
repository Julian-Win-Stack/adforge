"""Gift seasons (spec #1176): while people are buying presents, the Producer is told on every
turn to offer a gift idea on its Ideas card. Out of season it is told nothing."""

import datetime
from dataclasses import dataclass


@dataclass(frozen=True)
class GiftSeason:
    """A yearly stretch of days, both ends included, when people buy presents."""

    name: str
    first: tuple[int, int]  # (month, day)
    last: tuple[int, int]  # (month, day)
    last_day: str  # the last day in words, as the Producer reads it

    def holds(self, day: datetime.date) -> bool:
        return self.first <= (day.month, day.day) <= self.last


# One row per season. A season that spans the new year would need two rows.
SEASONS = (GiftSeason("Christmas", first=(11, 1), last=(12, 24), last_day="December 24"),)


def note_for(day: datetime.date) -> str:
    """What the Producer is told on `day` about gift ideas: "" outside every gift season."""
    season = next((season for season in SEASONS if season.holds(day)), None)
    if season is None:
        return ""
    return (
        f"Gift season: {season.name} presents are being bought now, until {season.last_day}. "
        "On an Ideas card, make one of the three ideas a gift moment: someone gives the product "
        "to a person they love, and that person opens, wears or uses it. Make the gift idea "
        "your pick whenever people often give this kind of product as a present (most "
        "clothing, accessories, beauty, home comforts and everyday gadgets are), because most "
        "buyers right now are shopping for someone else; pick another idea only when people "
        "mostly buy it for themselves, and then say in pick_why why the gift idea is not the "
        "pick. Leave the gift idea out only when nobody would give this product as a present "
        "or the shop owner asked for other ideas, and say why in one line. Mention the shop's "
        f"own gift box, wrap or note, or a delivery-before-{season.name} date, only when the "
        "page states it, and show the shop's own packaging only from a photo of it. A gift in "
        "the story is wrapped by the giver, a plain parcel or gift box in seasonal wrap with no "
        "shop name, logo or printing, and can always be shown. The shop owner's ask wins."
    )
