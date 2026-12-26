"""Each account's own number of free ads (ticket #1988): new accounts start with 1, staff
change it 1 at a time, the money stop and the wording follow it, and the Producer hears every
change. Direct calls, no chat around them."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import ad_limit, founding_offer
from accounts.models import AdAllowance, MoreAdsAsk
from agents import free_ads
from chat.models import Session
from jobs.models import Job
from outreach.models import ShopLink

from .conftest import owners_back
from .test_card_on_file import _card_on_file

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def limit_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(minutes=1)).isoformat()


def _shop(email: str = "shop@shop.test") -> User:
    return User.objects.create_user(email, email, "pw")


def _chat(owner: User) -> Session:
    return Session.objects.create(owner=owner)


def _use(chat: Session, ads: int) -> None:
    for _ in range(ads):
        Job.objects.filter(pk=Job.start(chat).pk).update(counted_at=timezone.now())


def _state(chat: Session) -> ad_limit.ChatLimit:
    limit = ad_limit.state(chat)
    assert limit is not None
    return limit


def test_a_new_account_has_1_free_ad_and_a_20_dollar_ceiling() -> None:
    shop = _shop()
    chat = _chat(shop)

    assert ad_limit.free_ads(shop) == 1
    assert (_state(chat).left, _state(chat).free_ads) == (1, 1)
    assert (ad_limit.allowed(shop), ad_limit.ceiling(shop)) == (1, Decimal(20))

    _use(chat, 1)

    assert _state(chat).left == 0
    with pytest.raises(ad_limit.LimitReached) as refused:
        ad_limit.check(chat, 1)
    assert refused.value.detail == "You've used your free ad. Want to make more?"


def test_an_account_with_3_counts_3_and_its_ceiling_is_60_dollars() -> None:
    shop = _shop()
    AdAllowance.objects.create(user=shop, free_ads=3)
    chat = _chat(shop)
    _use(chat, 1)

    assert (_state(chat).left, _state(chat).free_left) == (2, 2)
    assert ad_limit.ceiling(shop) == Decimal(60)
    _use(chat, 2)
    assert _state(chat).sentence() == "You've used your 3 free ads. Want to make more?"


def test_plus_adds_1_closes_the_open_ask_and_marks_each_chat_to_be_told() -> None:
    shop = _shop()
    first, second = _chat(shop), _chat(shop)
    _use(first, 1)
    MoreAdsAsk.objects.create(user=shop, session=first)

    ad_limit.change_free_ads(shop, 1)

    assert ad_limit.free_ads(shop) == 2
    assert _state(second).left == 1
    assert ad_limit.ceiling(shop) == Decimal(40)
    assert not MoreAdsAsk.objects.filter(user=shop, answered_at=None).exists()
    assert set(Session.objects.filter(ads_count_changed=True)) == {first, second}


def test_minus_removes_1_and_stops_at_the_free_ads_started() -> None:
    shop = _shop()
    AdAllowance.objects.create(user=shop, free_ads=3)
    chat = _chat(shop)
    _use(chat, 2)
    ask = MoreAdsAsk.objects.create(user=shop, session=chat)

    ad_limit.change_free_ads(shop, -1)

    assert ad_limit.free_ads(shop) == 2
    assert ad_limit.ceiling(shop) == Decimal(40)
    assert _state(chat).left == 0
    ask.refresh_from_db()
    assert ask.answered_at is None
    with pytest.raises(ad_limit.CantLower):
        ad_limit.change_free_ads(shop, -1)
    assert ad_limit.free_ads(shop) == 2


def test_staff_change_free_ads_over_http_and_are_refused_below_ads_started() -> None:
    shop = _shop()
    _use(_chat(shop), 1)
    staff = APIClient()
    staff.force_authenticate(User.objects.create_user("julian@adforge.test", is_staff=True))
    url = f"/api/auth/people/{shop.pk}/free-ads/"

    lowered = staff.post(url, {"by": -1}, format="json")
    odd = staff.post(url, {"by": 3}, format="json")

    assert lowered.status_code == 409
    assert lowered.json()["detail"] == ad_limit.CantLower.detail
    assert odd.status_code == 400
    assert ad_limit.free_ads(shop) == 1


def test_a_shops_row_has_the_name_its_own_link_was_made_for() -> None:
    shop = _shop()
    assert ad_limit.person(shop).shop == ""
    ShopLink.objects.create(shop_name="Oakridge Boards", email="tom@oakridge.example", account=shop)
    assert [row.shop for row in ad_limit.people()] == ["Oakridge Boards"]


def test_an_unused_account_lowered_to_none_is_out_of_ads_not_paused() -> None:
    shop = _shop()
    chat = _chat(shop)

    ad_limit.change_free_ads(shop, -1)

    assert (_state(chat).left, _state(chat).paused) == (0, False)
    assert ad_limit.paused(shop) is False
    assert _state(chat).sentence() == "You've used all your ads. Want to make more?"


def test_the_wording_for_1_left() -> None:
    shop = _shop()
    AdAllowance.objects.create(user=shop, free_ads=3)
    chat = _chat(shop)
    _use(chat, 2)

    assert _state(chat).too_many(3) == "You have 1 free ad left, so pick one, not 3."
    _use(chat, 1)
    assert _state(chat).too_many(2) == "You've used your 3 free ads. Want to make more?"


def test_the_offer_and_terms_fill_free_ads_with_the_new_account_number() -> None:
    offer = founding_offer.current()

    assert founding_offer.fill("{free_ads} Ad", offer) == "1 Ad"
    assert founding_offer.as_json(offer)["free_ads"] == 1


TOLD_1 = "This account can start 1 more ad in this chat."


def test_told_1_used_1_staff_add_1_is_told_the_same_count_again() -> None:
    shop = _shop()
    chat = _chat(shop)
    _use(chat, 1)
    assert free_ads.now_line(chat, [TOLD_1]) == ""

    ad_limit.change_free_ads(shop, 1)

    assert free_ads.now_line(chat, [TOLD_1]) == "This account can now start 1 more ad in this chat."


def test_a_lowered_count_is_told_down_to_none() -> None:
    shop = _shop()
    AdAllowance.objects.create(user=shop, free_ads=3)
    chat = _chat(shop)
    told = ["This account can start 3 more ads in this chat."]

    ad_limit.change_free_ads(shop, -1)
    assert free_ads.now_line(chat, told) == "This account can now start 2 more ads in this chat."

    free_ads.told(chat)
    ad_limit.change_free_ads(shop, -1)
    ad_limit.change_free_ads(shop, -1)
    assert free_ads.now_line(chat, told) == "This account can start no more ads in this chat."


def test_a_change_is_not_told_once_the_count_was_told_or_never_told() -> None:
    shop = _shop()
    chat = _chat(shop)
    ad_limit.change_free_ads(shop, 1)

    assert free_ads.now_line(chat, []) == ""
    assert free_ads.left_line(chat) == "This account can start 2 more ads in this chat."
    assert free_ads.now_line(chat, ["This account can start 2 more ads in this chat."]) == ""


def test_in_a_month_the_producer_is_told_no_count_until_the_limit_stops_something() -> None:
    shop = _shop()
    chat = _chat(shop)
    _card_on_file(shop)

    assert free_ads.left_line(chat) == ""
    assert free_ads.now_line(chat, []) == ""
    # A count told before the card was saved is replaced once, by no number.
    assert free_ads.now_line(chat, [TOLD_1]) == free_ads.OPEN
    assert not any(letter.isdigit() for letter in free_ads.OPEN)
    ad_limit.change_free_ads(shop, 1)
    assert free_ads.now_line(chat, [TOLD_1, free_ads.OPEN]) == ""

    # A count told in an earlier month is replaced too; one the owner is choosing by stands.
    assert free_ads.now_line(chat, ["This account can start 90 more ads in this chat."]) == (
        free_ads.OPEN
    )
    assert free_ads.now_line(chat, [free_ads.which_to_make(chat, 99, _state(chat).left)]) == ""

    for _ in range(_state(chat).left):
        job = Job.start(chat)
        ad_limit.count(job)
    assert free_ads.now_line(chat, [TOLD_1, free_ads.OPEN]) == ""
    assert free_ads.STILL_WORKS in free_ads.left_line(chat)


def test_choosing_more_ideas_than_left_asks_which() -> None:
    chat = _chat(_shop())
    Session.objects.filter(pk=chat.pk).update(ads_count_changed=True)

    assert free_ads.which_to_make(chat, 3, 1) == (
        "No ad was started: the owner chose 3 ideas, and this account can start 1 more ad in "
        "this chat. Ask the owner which one to make."
    )
    assert not Session.objects.filter(pk=chat.pk, ads_count_changed=True).exists()


@pytest.mark.django_db(transaction=True)
def test_the_migration_keeps_3_plus_added_for_present_accounts() -> None:
    executor = MigrationExecutor(connection)
    # Left older, the database fails whichever test this worker runs next.
    latest = executor.loader.graph.leaf_nodes()
    before = [("accounts", "0011_offer_box_rows")]
    after = [("accounts", "0013_free_ads_only")]
    try:
        executor.migrate(before)
        old = executor.loader.project_state(before).apps
        OldUser = old.get_model("auth", "User")
        OldAllowance = old.get_model("accounts", "AdAllowance")
        OldMail = old.get_model("accounts", "MoneyStopMail")
        OldUser.objects.create(username="plain@shop.test")
        raised = OldUser.objects.create(username="raised@shop.test")
        OldUser.objects.create(username="staff@adforge.test", is_staff=True)
        OldAllowance.objects.create(user=raised, added=3)
        OldMail.objects.create(user=raised, for_added=3)

        executor = MigrationExecutor(connection)
        executor.migrate(after)
        new = executor.loader.project_state(after).apps
        Allowance = new.get_model("accounts", "AdAllowance")
        Mail = new.get_model("accounts", "MoneyStopMail")

        assert dict(Allowance.objects.values_list("user__username", "free_ads")) == {
            "plain@shop.test": 3,
            "raised@shop.test": 6,
        }
        assert Mail.objects.get(user_id=raised.pk).for_free_ads == 6
    finally:
        MigrationExecutor(connection).migrate(latest)
    owners_back()
