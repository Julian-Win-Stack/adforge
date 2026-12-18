"""The free ad limit for ads asked in words (spec #1535, ticket #1537): an idea the owner types,
or a plan saved for an ad no card counted, uses one of the account's ads the same way a pick on
the Ideas card does, and at 0 left nothing paid starts. Through the chat, with a scripted
Producer and model services faked."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import ad_limit
from agents import free_ads, plan_card
from chat.models import Session
from gateway.fake import turn
from jobs.models import Job
from jobs.picture_rules import PEOPLE_BEFORE_PLAN

from .conftest import ScriptedProducer, paid_for, recorded, results_of, shop_owner
from .test_ad_limit import LIMIT_3, _counted, _limit
from .test_picker_labels import labelled_page  # noqa: F401 (a fixture)
from .test_plan_card import (
    CARD,
    OWNER_IDEA,
    WHICH_STONE,
    _answer,
    _card_shown,
    _option_card,
    _read_with_options,
    _the_card,
    _write_plan,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

STOPPED = free_ads.STOPPED
NOTICE = free_ads.NOTICE


@pytest.fixture
def limit_on(settings: Settings) -> None:
    settings.AD_LIMIT_FROM = (timezone.now() - timedelta(minutes=1)).isoformat()


def _picked(api: APIClient, session_id: str, ideas: list[int]) -> None:
    """The owner ticks `ideas` on the open Ideas card and presses Next."""
    answered = _answer(api, session_id, _the_card(api, session_id)["id"], ideas=ideas)
    assert answered.status_code == 201, answered.json()


def _stop_notices(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    return [
        message
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        if message["role"] == "notice" and message.get("wants_more_ads")
    ]


def _card_answer() -> str:
    """What the Ideas card tool answered, before the advice for the next step."""
    [answer] = results_of("show_plan_card")
    return answer.partition("\n\nAdvice for the step")[0]


def _take(**arguments: Any) -> tuple[str, dict[str, Any]]:
    return (
        "take_owners_idea",
        {"idea": None, "idea_number": None, "option_named": "", **arguments},
    )


@pytest.mark.usefixtures("limit_on")
def test_an_owners_typed_idea_uses_their_last_ad(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    _picked(api, session_id, [0, 1])

    producer.told("Also make one of a gift for my sister.", _take(idea=OWNER_IDEA), "On it.")

    [taken] = results_of("take_owners_idea")
    direction, _, guidance = taken.partition(plan_card.BEFORE_PLAN)
    assert direction.endswith("from it now.\n\n")
    assert guidance.endswith(f"{plan_card.CLOSEST_PHOTO_SHOT}\n{PEOPLE_BEFORE_PLAN}")
    assert _limit(api, session_id) == {**LIMIT_3, "left": 0, "free_left": 0}
    assert _counted() == 3


@pytest.mark.usefixtures("limit_on")
@pytest.mark.parametrize(
    "take",
    [{"idea": OWNER_IDEA}, {"idea_number": 2}],
    ids=["their own idea", "another ad of a card idea"],
)
def test_at_no_ads_left_words_start_nothing_and_the_owner_is_shown_the_stop(
    take: dict[str, Any],
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    _picked(api, session_id, [0, 1, 2])
    ads_before = Job.with_dropped.filter(session_id=session_id).count()
    paid_before = paid_for()

    producer.told("Make another ad.", _take(**take), "I can't start another ad here.")

    assert results_of("take_owners_idea") == [STOPPED]
    assert Job.with_dropped.filter(session_id=session_id).count() == ads_before
    assert paid_for() == paid_before
    assert _counted() == 3
    assert recorded(api, session_id, kind="ad_limit_reached") == [("info", NOTICE)]
    [notice] = _stop_notices(api, session_id)
    assert notice["text"] == NOTICE


@pytest.mark.usefixtures("limit_on")
def test_typed_words_choosing_more_ideas_than_are_left_start_what_is_left_in_order(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    _picked(api, session_id, [0])

    producer.told("Make all three ideas too.", _take(idea_numbers=[1, 2, 3]), "On it.")

    [taken] = results_of("take_owners_idea")
    assert taken.count(": I kept") == 2
    direction, _, guidance = taken.partition("\n\n" + plan_card.BEFORE_PLAN)
    last = direction.splitlines()[-1]
    assert last.startswith("Idea 3 ")
    assert free_ads.NONE_LEFT in last
    assert guidance.endswith(plan_card.CLOSEST_PHOTO_SHOT)
    assert PEOPLE_BEFORE_PLAN not in guidance
    assert Job.with_dropped.filter(session_id=session_id).count() == 3
    assert _counted() == 3
    assert len(_stop_notices(api, session_id)) == 1


@pytest.mark.usefixtures("limit_on")
def test_ticks_with_the_owners_words_count_each_ad_the_take_starts(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond(
        "produce", turn(calls=[_take(idea_numbers=[1, 2])]), turn(says="On it.")
    )

    answered = _answer(
        api,
        session_id,
        _the_card(api, session_id)["id"],
        choices={},
        ideas=[0, 1],
        idea="Both at night, please.",
    )

    assert answered.status_code == 201, answered.json()
    assert Job.objects.filter(session_id=session_id).count() == 2
    assert _counted() == 2
    assert _limit(api, session_id) == {**LIMIT_3, "left": 1, "free_left": 1}


@pytest.mark.usefixtures("limit_on")
def test_the_owners_own_words_on_the_card_count_one_ad_when_taken(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(calls=[_take(idea=OWNER_IDEA)]), turn(says="On."))

    answered = _answer(
        api,
        session_id,
        _the_card(api, session_id)["id"],
        choices={},
        idea="Someone drinking it on the morning train",
    )

    assert answered.status_code == 201, answered.json()
    assert Job.objects.filter(session_id=session_id).count() == 1
    assert _counted() == 1
    assert _limit(api, session_id) == {**LIMIT_3, "left": 2, "free_left": 2}


@pytest.mark.usefixtures("limit_on")
def test_an_option_no_photo_shows_uses_no_ad_until_the_ad_is_taken_with_one_that_does(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,
) -> None:
    card = _option_card(WHICH_STONE, one_agent=True)
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz", "Onyx"],
        turn(calls=[("show_plan_card", card)]),
    )
    producer.told(
        "Go with the first idea in Onyx.",
        _take(idea_number=1, option_named="Onyx"),
        turn(calls=[("show_plan_card", card)]),
    )

    assert "No product photo shows Onyx" in results_of("take_owners_idea")[0]
    assert _counted() == 0

    producer.told("Fine, Jade then.", _take(idea_number=1, option_named="Jade"), "On it.")

    assert _counted() == 1
    assert _limit(api, session_id) == {**LIMIT_3, "left": 2, "free_left": 2}


def _another_product_used_the_free_ads() -> None:
    """The owner's free ads went to an earlier chat, so none are left in this one."""
    first = Session.objects.create(owner=shop_owner())
    for _ in range(ad_limit.FREE_ADS):
        Job.start(first)
    Job.with_dropped.filter(session=first).update(counted_at=timezone.now())


@pytest.mark.usefixtures("limit_on")
def test_a_first_plan_of_an_ad_no_card_counted_is_counted(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.told("Plan your pick.", _write_plan(), "Planned.")

    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    assert _counted() == 1
    assert _limit(api, session_id) == {**LIMIT_3, "left": 2, "free_left": 2}


@pytest.mark.usefixtures("limit_on")
def test_a_first_plan_at_no_ads_left_is_stopped_before_anything_is_made(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _another_product_used_the_free_ads()
    _card_shown(producer, product_page_url)
    producer.told("Plan your pick.", _write_plan(), "I can't start it.")

    assert [told.partition("\n\nAdvice for the step")[0] for told in results_of("write_plan")] == [
        STOPPED
    ]
    assert "plan_ad" not in paid_for()
    job = Job.objects.get(session_id=session_id)
    assert job.counted_at is None
    assert not job.scenes.exists()
    [notice] = _stop_notices(api, session_id)
    assert notice["text"] == NOTICE


@pytest.mark.usefixtures("limit_on")
def test_a_replan_of_a_counted_ad_works_at_no_ads_left(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond(
        "produce",
        turn(calls=[_write_plan()]),
        turn(says="Planned."),
    )
    _picked(api, session_id, [0])
    session = Session.objects.get(pk=session_id)
    # The other free ads went to other ads in this chat.
    for _ in range(ad_limit.FREE_ADS - 1):
        Job.with_dropped.filter(pk=Job.start(session).pk).update(counted_at=timezone.now())
    assert _limit(api, session_id)["left"] == 0

    producer.told("Make it brighter.", ("write_plan", {**_write_plan()[1], "ad": 1}), "Done.")

    assert [told.startswith("Saved 3 scenes") for told in results_of("write_plan")] == [True] * 2
    assert _stop_notices(api, session_id) == []


@pytest.mark.usefixtures("limit_on")
def test_the_ideas_card_answer_ends_with_how_many_ads_can_still_start(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    _card_shown(producer, product_page_url)

    told = free_ads.left_line(Session.objects.get(pk=session_id))
    assert " 3 " in told
    assert _card_answer().endswith(told)


def test_the_ideas_card_answer_is_unchanged_with_the_limit_off(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    _card_shown(producer, product_page_url)

    assert _card_answer() == "The Ideas card is shown."


@pytest.mark.usefixtures("limit_on")
def test_the_ideas_card_answer_at_no_ads_left_says_what_still_works(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    _another_product_used_the_free_ads()
    _card_shown(producer, product_page_url, card=CARD)

    told = free_ads.left_line(Session.objects.get(pk=session_id))
    assert free_ads.STILL_WORKS in told
    assert _card_answer().endswith(told)


def test_an_ad_picked_before_the_limit_plans_at_no_ads_left(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    _picked(api, session_id, [0])
    settings.AD_LIMIT_FROM = timezone.now().isoformat()
    _another_product_used_the_free_ads()
    assert _limit(api, session_id)["left"] == 0

    producer.told("Plan it.", ("write_plan", {**_write_plan()[1], "ad": 1}), "Planned.")

    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    assert Job.objects.get(session_id=session_id).counted_at is None
    assert _stop_notices(api, session_id) == []
