"""An Instantly inbox's own daily limit, lowered for the follow-ups and put back. Instantly is a
fake; no inbox is touched."""

from datetime import timedelta

import pytest

from adforge import monitoring
from outreach import automatic_follow_up, inbox_limits, instantly
from outreach.models import LoweredInbox

pytestmark = pytest.mark.django_db

INBOX = "al@sender.example"
TODAY = automatic_follow_up._today().date()
TOMORROW = TODAY + timedelta(days=1)


class FakeLimits:
    """The limits Instantly has. With `fails`, the next change is refused, or taken unheard."""

    def __init__(self) -> None:
        self.now: dict[str, int | None] = {}
        self.asked: list[tuple[str, int | None]] = []
        self.fails: str = ""

    def campaign_limit(self, inbox: str) -> int | None:
        if self.fails == "down":
            raise instantly.NoAnswer("Instantly didn't answer.")
        if self.fails == "gone":
            raise instantly.Gone("Instantly has no such thing.")
        return self.now.get(inbox, 30)

    def set_campaign_limit(self, inbox: str, limit: int | None) -> None:
        self.asked.append((inbox, limit))
        if self.fails != "refused":
            self.now[inbox] = limit
        if self.fails:
            raise instantly.NoAnswer("Instantly didn't answer.")


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> FakeLimits:
    fake = FakeLimits()
    monkeypatch.setattr(instantly, "campaign_limit", fake.campaign_limit)
    monkeypatch.setattr(instantly, "set_campaign_limit", fake.set_campaign_limit)
    return fake


def lower(to: int) -> int | None:
    return inbox_limits.lower(INBOX, to, TODAY)


def put_back() -> None:
    inbox_limits.put_back(before=TOMORROW)


@pytest.mark.parametrize("usual", [30, None])
def test_it_is_lowered_for_the_day_and_put_back_after(
    limits: FakeLimits, usual: int | None
) -> None:
    limits.now[INBOX] = usual
    assert (lower(23), lower(25), lower(15)) == (23, 23, 15)
    inbox_limits.put_back(before=TODAY)
    assert limits.now[INBOX] == 15
    put_back()
    assert limits.now[INBOX] == usual
    assert limits.asked == [(INBOX, 23), (INBOX, 15), (INBOX, usual)]
    assert not LoweredInbox.objects.exists()


def test_an_inbox_already_low_enough_is_left_alone(limits: FakeLimits) -> None:
    limits.now[INBOX] = 20
    assert lower(23) == 20
    assert limits.asked == [] and not LoweredInbox.objects.exists()


def test_an_inbox_whose_day_is_all_follow_ups_is_never_set_to_none(limits: FakeLimits) -> None:
    assert lower(-4) == 1


@pytest.mark.parametrize("fails", ["refused", "taken unheard"])
@pytest.mark.parametrize("before", [(), (23,)])
def test_the_old_limit_comes_back_after_a_change_that_failed(
    limits: FakeLimits, fails: str, before: tuple[int, ...]
) -> None:
    for to in before:
        lower(to)
    limits.fails = fails
    with pytest.raises(instantly.NoAnswer):
        lower(15)
    limits.fails = ""
    put_back()
    assert limits.campaign_limit(INBOX) == 30
    assert not LoweredInbox.objects.exists()


def test_a_change_that_failed_is_asked_for_again_the_same_day(limits: FakeLimits) -> None:
    limits.fails = "refused"
    with pytest.raises(instantly.NoAnswer):
        lower(15)
    limits.fails = ""
    assert lower(15) == 15
    put_back()
    assert limits.now[INBOX] == 30


@pytest.mark.parametrize("fails", ["refused", "taken unheard", "down"])
def test_putting_it_back_is_tried_until_it_works(limits: FakeLimits, fails: str) -> None:
    lower(15)
    limits.fails = fails
    put_back()
    assert LoweredInbox.objects.exists()
    limits.fails = ""
    put_back()
    assert limits.now[INBOX] == 30
    assert not LoweredInbox.objects.exists()


@pytest.mark.parametrize("by_hand", [10, 30, 40])
def test_a_limit_julian_changed_meanwhile_is_his(limits: FakeLimits, by_hand: int) -> None:
    lower(23)
    limits.now[INBOX] = by_hand
    assert lower(5) == by_hand
    put_back()
    assert limits.now[INBOX] == by_hand
    assert limits.asked == [(INBOX, 23)]
    # From the next day on, his is the one that is lowered and put back.
    assert lower(5) == 5
    put_back()
    assert limits.now[INBOX] == by_hand


def test_an_old_limit_that_stays_away_is_told(
    limits: FakeLimits, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr(monitoring, "failed", lambda kind, text, **tags: told.append(kind))
    lower(23)
    limits.fails = "down"
    put_back()
    assert told == []
    LoweredInbox.objects.update(day=TODAY - timedelta(days=2))
    put_back()
    assert told == ["inbox_limit_not_put_back"]


def test_an_inbox_removed_from_instantly_is_forgotten(limits: FakeLimits) -> None:
    lower(23)
    limits.fails = "gone"
    put_back()
    assert not LoweredInbox.objects.exists()
