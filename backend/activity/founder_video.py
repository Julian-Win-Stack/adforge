"""Who watched Julian's video in the founding offer's box, from which place and how far (ticket
#2116). One look at a box is one row (a page load, a place, a chat), updated while the box is open
(activity/recording.py): `offer_seen` for an account or on the pay link's page, `shared_offer` on a
sent ad's page. Its details name the saved video it showed, so a new video starts the numbers again
and the older ones' rows stay."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.db.models import Q

from accounts.models import Card, FounderVideo

from . import staff_looks
from .models import Row

KINDS = (Row.Kind.OFFER_SEEN, Row.Kind.SHARED_OFFER)
SENT_AD, PAY_LINK = "sent_ad", "pay"
# Where a shop sees the box, as the Offer page's table names it.
PLACES = {
    "stop": "Out of free ads",
    "meter": "See pricing",
    "download": "Download press",
    SENT_AD: "An ad you sent",
    PAY_LINK: "Pay link",
}
# Shorter than this the video only flashed by.
_PLAYED_SECONDS = 3


def details(raw: Mapping[str, Any], number: Any) -> dict[str, Any]:
    """What a row keeps of the video from one report of a look; nothing when the box had none."""
    video = raw.get("founder_video")
    if isinstance(video, bool) or not isinstance(video, int):
        return {}
    return {
        "founder_video": video,
        "silent": number(raw.get("silent")) or 0.0,
        "sound": raw.get("sound") is True,
        "furthest": number(raw.get("furthest")) or 0.0,
        "ended": raw.get("ended") is True,
        "length": number(raw.get("length")),
    }


def is_ours(said: Mapping[str, Any]) -> bool:
    """Whether a look names a video staff did put in, or none."""
    video = said.get("founder_video")
    return video is None or FounderVideo.objects.filter(pk=video).exists()


def words(said: Mapping[str, Any]) -> str:
    """What the look's video did, to follow "Saw the founding offer": blank when it did nothing."""
    from .timeline import played_to  # The timeline reads this one.

    did = []
    if silent := int(said.get("silent") or 0):
        did.append(f"Julian's video played with no sound for {silent} s")
    if said.get("sound"):
        did.append(
            "Watched Julian's video to the end"
            if said.get("ended")
            else f"Played Julian's video with sound, to {played_to(dict(said))}"
        )
    return "".join(f" · {one}" for one in did)


@dataclass
class _Look:
    """One person's looks, at one place or at all of them, at their furthest."""

    first: datetime
    silent: float = 0.0
    sound: bool = False
    furthest: float = 0.0
    ended: bool = False

    def add(self, row: Row) -> None:
        said = row.details
        self.first = min(self.first, row.at)
        self.silent = max(self.silent, said.get("silent") or 0.0)
        self.sound = self.sound or bool(said.get("sound"))
        self.furthest = max(self.furthest, said.get("furthest") or 0.0)
        self.ended = self.ended or bool(said.get("ended"))


type _Person = tuple[str, object]


def _person(row: Row) -> _Person:
    # A sent ad's page never says which account watches, so a shop signed in there counts there
    # as its browser, and once more in the total.
    if row.user_id is not None:
        return "account", row.user_id
    return ("viewer", row.viewer) if row.viewer else ("page", row.page)


def table(video: FounderVideo | None) -> list[dict[str, Any]]:
    """The Offer page's numbers for the video saved now: a row per place and a total. They count
    people, each once per place (and once in the total) at their furthest; staff are left out."""
    if video is None:
        return []
    staff = staff_looks.staff_viewers()
    places: dict[str, dict[_Person, _Look]] = {place: {} for place in PLACES}
    total: dict[_Person, _Look] = {}
    found = Row.objects.filter(kind__in=KINDS, details__founder_video=video.pk)
    for row in found.only("user", "viewer", "page", "at", "details", "hidden_at"):
        place = places.get(str(row.details.get("where")))
        if place is None or not staff_looks.counts(row, staff):
            continue
        for looks in (place, total):
            looks.setdefault(_person(row), _Look(row.at)).add(row)
    cards = _cards(total)
    length = video.seconds or 0.0
    rows = [(PLACES[place], looks) for place, looks in places.items()] + [("Total", total)]
    return [{"place": name} | _counted(looks, cards, length) for name, looks in rows]


def _counted(
    looks: dict[_Person, _Look], cards: dict[_Person, datetime], length: float
) -> dict[str, int]:
    every = looks.values()
    return {
        "saw": len(looks),
        "silent": sum(one.silent >= _PLAYED_SECONDS for one in every),
        "sound": sum(one.sound for one in every),
        "half": sum(one.sound and (one.ended or one.furthest >= length / 2) for one in every),
        "end": sum(one.sound and one.ended for one in every),
        "card": sum(who in cards and cards[who] >= one.first for who, one in looks.items()),
    }


def _cards(people: Iterable[_Person]) -> dict[_Person, datetime]:
    """When each of these people last saved a card, or paid."""
    accounts = [who for kind, who in people if kind == "account"]
    viewers = [who for kind, who in people if kind == "viewer"]
    saved: dict[_Person, datetime] = {}
    found = Card.objects.filter(Q(user__in=accounts) | Q(page__viewer__in=viewers))
    for account, viewer, at in found.order_by("saved_at").values_list(
        "user_id", "page__viewer", "saved_at"
    ):
        saved["account", account] = at
        if viewer:
            saved["viewer", viewer] = at
    return saved
