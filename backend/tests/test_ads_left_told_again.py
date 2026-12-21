"""When the number of ads an account can still start in a chat changes after the Producer was
told it (staff changed its free ads, a card was saved), the Producer is told once, in a note at
the end of its conversation that replaces the earlier telling (#1607). Through the chat, with
a scripted Producer and model services faked; the asserts read what the Producer was given."""

from collections.abc import Sequence

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from accounts import ad_limit
from agents import free_ads, plan_card
from agents.changing_facts import ADS_LEFT, REPLACES
from agents.loop import SYSTEM_NOTE
from agents.models import SystemNote
from chat.models import Session
from gateway.fake import turn
from gateway.types import Happened, StepFinished, ToolUse
from jobs.picture_rules import PEOPLE_BEFORE_PLAN

from .conftest import ScriptedProducer, results_of, shop_owner
from .test_ad_limit_words import (
    _another_product_used_the_free_ads,
    _card_answer,
    _picked,
    _stop_notices,
    _take,
    limit_on,  # noqa: F401 (a fixture)
)
from .test_card_on_file import _card_on_file, offer_on, stripe  # noqa: F401 (fixtures)
from .test_plan_card import CARD, OWNER_IDEA, _card_shown

pytestmark = [
    pytest.mark.usefixtures("three_free_ads"),
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _last_given(producer: ScriptedProducer) -> list[Happened]:
    [*_, last] = [
        request.handoff.conversation
        for request in producer.fake_model.turns_taken
        if request.purpose == "produce"
    ]
    return last


def _count_notes(conversation: Sequence[Happened]) -> list[str]:
    notes = {
        f"note:{note.pk}"
        for note in SystemNote.objects.filter(kind=SystemNote.Kind.CHANGING_FACT)
        if (note.fact or {}).get("key") == ADS_LEFT
    }
    return [
        each.text.partition(f"{SYSTEM_NOTE} ")[2]
        for each in conversation
        if isinstance(each, StepFinished) and each.source_id in notes
    ]


def _now(left: int) -> str:
    ads = "ad" if left == 1 else "ads"
    return f"{REPLACES}\nThis account can now start {left} more {ads} in this chat."


def _told_none_left(producer: ScriptedProducer, product_page_url: str) -> None:
    _another_product_used_the_free_ads()
    _card_shown(producer, product_page_url, card=CARD)
    assert free_ads.STILL_WORKS in _card_answer()


@pytest.mark.usefixtures("limit_on")
def test_ads_added_after_none_left_are_told_once_at_the_end(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    _told_none_left(producer, product_page_url)
    card_answer = _card_answer()

    ad_limit.change_free_ads(shop_owner(), 1)
    producer.told("Can you make another one?", "Yes.")

    given = _last_given(producer)
    assert _count_notes(given) == [_now(1)]
    [note] = [each for each in given if isinstance(each, StepFinished) and REPLACES in each.text]
    [card] = [each for each in given if isinstance(each, ToolUse) and each.tool == "show_plan_card"]
    assert given.index(card) < given.index(note)
    # The Ideas card answer keeps its words (ADR 0026).
    assert _card_answer() == card_answer

    producer.told("Thanks.", "You're welcome.")

    assert _count_notes(_last_given(producer)) == [_now(1)]


@pytest.mark.usefixtures("limit_on")
def test_after_the_note_an_ad_asked_in_words_starts(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _told_none_left(producer, product_page_url)
    ad_limit.change_free_ads(shop_owner(), 1)

    producer.told("Make one of a gift for my sister.", _take(idea=OWNER_IDEA), "On it.")

    assert _count_notes(_last_given(producer)) == [_now(1)]
    [taken] = results_of("take_owners_idea")
    direction, _, guidance = taken.partition(plan_card.BEFORE_PLAN)
    assert direction.endswith("from it now.\n\n")
    assert guidance.endswith(f"{plan_card.CLOSEST_PHOTO_SHOT}\n{PEOPLE_BEFORE_PLAN}")
    assert _stop_notices(api, session_id) == []


@pytest.mark.usefixtures("limit_on")
def test_a_count_that_went_down_is_not_told_again(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    _picked(api, session_id, [0])

    producer.told("How is it going?", "Working on it.")

    assert _count_notes(_last_given(producer)) == []


@pytest.mark.usefixtures("limit_on")
def test_each_rise_is_told_in_order(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    _told_none_left(producer, product_page_url)
    ad_limit.change_free_ads(shop_owner(), 1)
    producer.told("Any news?", "You can start ads again.")
    ad_limit.change_free_ads(shop_owner(), 1)

    producer.told("And now?", "Even more.")

    assert _count_notes(_last_given(producer)) == [
        _now(1),
        _now(2),
    ]


@pytest.mark.usefixtures("limit_on")
def test_a_chat_whose_owner_became_staff_is_not_told_a_count(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    _told_none_left(producer, product_page_url)
    owner = shop_owner()
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    ad_limit.change_free_ads(owner, 1)

    producer.told("Any news?", "None.")

    assert _count_notes(_last_given(producer)) == []


@pytest.mark.usefixtures("limit_on")
def test_with_the_limit_turned_off_no_count_is_told(
    producer: ScriptedProducer, product_page_url: str, session_id: str, settings: Settings
) -> None:
    _told_none_left(producer, product_page_url)
    settings.AD_LIMIT_FROM = ""
    ad_limit.change_free_ads(shop_owner(), 1)

    producer.told("Any news?", "None.")

    assert _count_notes(_last_given(producer)) == []


@pytest.mark.usefixtures("offer_on")
def test_a_saved_card_raises_the_count_in_a_chat_told_none_left(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    _told_none_left(producer, product_page_url)
    _card_on_file(shop_owner())
    left = ad_limit.state(Session.objects.get(pk=session_id))
    assert left is not None and left.left > 0

    producer.told("I added my card.", "Great.")

    assert _count_notes(_last_given(producer)) == [_now(left.left)]
