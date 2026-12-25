"""The free ad limit (spec #1535, ticket #1536): each idea picked on the Ideas card uses one of
the account's ads, through the chat, with a scripted Producer and model services faked."""

import threading
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import close_old_connections, connection, transaction
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import ad_limit
from accounts.auth import machine_user
from accounts.models import AdAllowance
from chat.models import Session
from gateway.fake import turn
from gateway.models import ModelCall
from jobs.models import Job, PlanCard

from .conftest import ScriptedProducer, shop_owner, signed_in_client
from .test_plan_card import _answer, _card_shown, _the_card

pytestmark = [
    pytest.mark.usefixtures("three_free_ads"),
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture
def limit_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(minutes=1)).isoformat()


def _limit(api: APIClient, session_id: str) -> Any:
    return api.get(f"/api/sessions/{session_id}/").json()["ad_limit"]


def _polled_limit(api: APIClient, session_id: str) -> str | None:
    header: str | None = api.get(f"/api/sessions/{session_id}/messages/").headers.get("X-Ad-Limit")
    return header


def _another_card(session: Session, card: dict[str, Any]) -> int:
    """An open Ideas card in `session`, the same as one the Producer showed."""
    return PlanCard.objects.create(session=session, card=deepcopy(card)).pk


def _shown_card(session_id: str) -> dict[str, Any]:
    card: dict[str, Any] = PlanCard.objects.filter(session_id=session_id).first().card  # type: ignore[union-attr]
    return card


def _counted(user: User | None = None) -> int:
    return Job.with_dropped.filter(
        session__owner=user or shop_owner(), counted_at__isnull=False
    ).count()


LIMIT_3 = {
    "left": 3,
    "free_left": 3,
    "asked": False,
    "paused": False,
    "free_ads": 3,
    "download_open": True,
}


def test_with_the_limit_off_nothing_is_counted_and_the_chat_has_no_limit(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))

    assert (
        _answer(api, session_id, _the_card(api, session_id)["id"], ideas=[0, 1, 2]).status_code
        == 201
    )

    assert _limit(api, session_id) is None
    assert _polled_limit(api, session_id) is None
    assert _counted() == 0


@pytest.mark.usefixtures("limit_on")
def test_picks_use_free_ads_and_the_rest_start_later_in_the_same_chat(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    assert _limit(api, session_id) == LIMIT_3
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))

    answered = _answer(api, session_id, _the_card(api, session_id)["id"], ideas=[0, 1])

    assert answered.status_code == 201, answered.json()
    assert answered.json()["session"]["ad_limit"] == {**LIMIT_3, "left": 1, "free_left": 1}
    assert _polled_limit(api, session_id) == (
        '{"left": 1, "free_left": 1, "asked": false, "paused": false, "free_ads": 3,'
        ' "download_open": true}'
    )
    session = Session.objects.get(pk=session_id)
    later = _another_card(session, _shown_card(session_id))
    jobs_before = Job.objects.filter(session_id=session_id).count()

    too_many = _answer(api, session_id, later, ideas=[1, 2])

    assert too_many.status_code == 409
    assert too_many.json() == {
        "detail": "You have 1 free ad left, so pick one, not 2.",
        "code": "ad_limit",
        "ad_limit": {**LIMIT_3, "left": 1, "free_left": 1},
    }
    assert PlanCard.objects.get(pk=later).answered_at is None
    assert Job.objects.filter(session_id=session_id).count() == jobs_before
    producer.fake_model.respond("produce", turn(says="On it."))

    assert _answer(api, session_id, later, ideas=[2]).status_code == 201

    assert _limit(api, session_id) == {**LIMIT_3, "left": 0, "free_left": 0}
    assert _counted() == 3
    last = _another_card(session, _shown_card(session_id))
    refused = _answer(api, session_id, last, use_picks=True)
    assert refused.status_code == 409
    assert refused.json()["detail"] == "You've used your 3 free ads. Want to make more?"
    assert _counted() == 3


@pytest.mark.usefixtures("limit_on")
def test_the_3_free_ads_are_for_the_whole_account_in_any_chat(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, _the_card(api, session_id)["id"], ideas=[0]).status_code == 201
    second = Session.objects.create(owner=shop_owner())
    card = _another_card(second, _shown_card(session_id))

    # The ad started in the first chat used one of the account's 3 free ads.
    assert _limit(api, str(second.pk)) == {**LIMIT_3, "left": 2, "free_left": 2}
    producer.fake_model.respond("produce", turn(says="On it."))

    assert _answer(api, str(second.pk), card, ideas=[1, 2]).status_code == 201

    assert _limit(api, str(second.pk)) == {**LIMIT_3, "left": 0, "free_left": 0}
    assert _limit(api, session_id) == {**LIMIT_3, "left": 0, "free_left": 0}
    third = Session.objects.create(owner=shop_owner())
    refused = _answer(api, str(third.pk), _another_card(third, _shown_card(session_id)), ideas=[0])
    assert refused.status_code == 409
    assert refused.json()["detail"] == "You've used your 3 free ads. Want to make more?"
    assert not Job.objects.filter(session=third).exists()

    AdAllowance.objects.create(user=shop_owner(), free_ads=6)

    # Raised free ads work in any chat too.
    for chat in (session_id, str(second.pk), str(third.pk)):
        assert _limit(api, chat) == {**LIMIT_3, "left": 3, "free_left": 3, "free_ads": 6}


@pytest.mark.usefixtures("limit_on")
def test_a_dropped_ad_still_counts_and_a_copied_chat_changes_nothing(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    assert (
        _answer(api, session_id, _the_card(api, session_id)["id"], ideas=[0, 1]).status_code == 201
    )
    Job.objects.filter(session_id=session_id, number=2).update(dropped_at=timezone.now())

    assert _limit(api, session_id)["left"] == 1

    copied = api.post(f"/api/sessions/{session_id}/copy/")
    assert copied.status_code == 201, copied.json()
    copy_id = copied.json()["id"]
    assert Job.with_dropped.filter(session_id=copy_id).count() == 2
    assert _counted() == 2
    assert _limit(api, session_id)["left"] == 1
    # The copy shares the account's ads: still 1 left, in either chat.
    assert _limit(api, copy_id)["left"] == 1


@pytest.mark.usefixtures("limit_on")
def test_two_chats_racing_for_the_last_ad_cannot_both_win() -> None:
    owner = shop_owner()
    used = Session.objects.create(owner=owner)
    for _ in range(2):
        Job.objects.filter(pk=Job.start(used).pk).update(counted_at=timezone.now())
    racing = [Job.start(used), Job.start(used)]
    took_it = threading.Event()
    results: list[str] = []

    def first() -> None:
        try:
            with transaction.atomic():
                ad_limit.count(Job.objects.get(pk=racing[0].pk))
                took_it.set()
                # Hold the account until the second has had time to try.
                threading.Event().wait(0.5)
            results.append("first counted")
        finally:
            connection.close()

    def second() -> None:
        took_it.wait(5)
        try:
            with transaction.atomic():
                ad_limit.count(Job.objects.get(pk=racing[1].pk))
            results.append("second counted")
        except ad_limit.LimitReached:
            results.append("second refused")
        finally:
            connection.close()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    close_old_connections()

    assert sorted(results) == ["first counted", "second refused"]
    assert _counted(owner) == 3


@pytest.mark.usefixtures("limit_on")
def test_staff_the_machine_key_and_ownerless_chats_are_never_limited() -> None:
    staff = User.objects.create(username="staff@shop.test", email="staff@shop.test", is_staff=True)
    for user in (staff, machine_user()):
        chat = Session.objects.create(owner=user)
        assert signed_in_client(user).get(f"/api/sessions/{chat.pk}/").json()["ad_limit"] is None
        job = Job.start(chat)
        with transaction.atomic():
            ad_limit.count(job)
        assert Job.objects.get(pk=job.pk).counted_at is None
    nobodys = Session.objects.create(owner=None)
    assert ad_limit.state(nobodys) is None
    # Staff looking at a shop's chat see the shop's limit, not their own.
    theirs = Session.objects.create(owner=shop_owner())
    assert signed_in_client(staff).get(f"/api/sessions/{theirs.pk}/").json()["ad_limit"] == (
        LIMIT_3
    )


def test_ads_counted_before_the_limit_was_turned_on_do_not_count(
    settings: Settings,
) -> None:
    owner = shop_owner()
    chat = Session.objects.create(owner=owner)
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(hours=2)).isoformat()
    for _ in range(3):
        with transaction.atomic():
            ad_limit.count(Job.start(chat))
    assert ad_limit.state(chat).left == 0  # type: ignore[union-attr]

    settings.AD_LIMIT_FROM = timezone.now().isoformat()

    assert ad_limit.state(chat) == ad_limit.ChatLimit(
        left=3, free_left=3, asked=False, paused=False, free_ads=3
    )


def test_spent_counts_only_calls_since_the_limit_and_not_a_copys_old_calls(
    settings: Settings,
) -> None:
    owner = shop_owner()
    chat = Session.objects.create(owner=owner)
    switched_on = timezone.now()
    settings.AD_LIMIT_FROM = switched_on.isoformat()

    def call(session: Session, cost: str, at: Any) -> None:
        made = ModelCall.objects.create(
            session=session,
            cost_usd=Decimal(cost),
            purpose="produce",
            handoff={},
            attempt=1,
            duration_ms=1,
        )
        ModelCall.objects.filter(pk=made.pk).update(created_at=at)

    Session.objects.filter(pk=chat.pk).update(created_at=switched_on - timedelta(days=1))
    call(chat, "100", switched_on - timedelta(hours=1))
    call(chat, "45.50", switched_on + timedelta(minutes=1))
    # A copy made now keeps its calls' old times, from before the copy existed.
    copy = Session.objects.create(owner=owner)
    Session.objects.filter(pk=copy.pk).update(created_at=switched_on + timedelta(minutes=10))
    call(copy, "30", switched_on + timedelta(minutes=1))
    call(Session.objects.create(owner=None), "500", switched_on + timedelta(minutes=1))

    assert ad_limit.spent(owner) == Decimal("45.50")
    assert ad_limit.ceiling(owner) == Decimal(60)
    assert ad_limit.paused(owner) is False

    call(chat, "14.50", switched_on + timedelta(minutes=2))

    assert ad_limit.paused(owner) is True
    assert ad_limit.state(chat).paused is True  # type: ignore[union-attr]
    AdAllowance.objects.create(user=owner, free_ads=6)
    assert ad_limit.ceiling(owner) == Decimal(120)
    assert ad_limit.paused(owner) is False

    settings.AD_LIMIT_FROM = ""
    assert ad_limit.spent(owner) == Decimal(0)
    assert ad_limit.paused(owner) is False


@pytest.mark.parametrize("typo", ["next monday", "2026-13-01T00:00Z"])
def test_a_typo_in_the_switch_stops_the_app_from_starting(typo: str, settings: Settings) -> None:
    from django.apps import apps
    from django.core.exceptions import ImproperlyConfigured

    settings.AD_LIMIT_FROM = typo

    with pytest.raises(ImproperlyConfigured, match="AD_LIMIT_FROM"):
        apps.get_app_config("accounts").ready()


@pytest.mark.usefixtures("limit_on")
def test_two_asks_at_once_make_one_open_ask() -> None:
    from accounts.models import MoreAdsAsk

    owner = shop_owner()
    chat = Session.objects.create(owner=owner)
    ready = threading.Barrier(2)
    made: list[bool] = []

    def tap() -> None:
        try:
            ready.wait(5)
            made.append(ad_limit.ask(owner, chat)[1])
        finally:
            connection.close()

    threads = [threading.Thread(target=tap) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    close_old_connections()

    assert sorted(made) == [False, True]
    assert MoreAdsAsk.objects.filter(user=owner, answered_at=None).count() == 1
