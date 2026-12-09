"""An ad left empty by an Ideas card answered only in the owner's words is reused by the next
card answer, so no leftover ad keeps the Producer asking about it (#1463)."""

from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper
from rest_framework.test import APIClient

from agents.models import SystemNote, ToolCall
from gateway.fake import turn
from jobs.models import Job, PlanCard, ProducedItem, Scene

from .conftest import ScriptedProducer, given_to_the_producer, producer_turns, results_of
from .test_plan_card import CARD, IDEAS, _answer, _card_shown
from .test_typed_card_answers import _take

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

AGAIN = "i just sent text. look at it and think again and propose again"
NEW_CARD = turn(calls=[("show_plan_card", {**CARD, "why": "They asked for new ideas."})])


def _ads(session_id: str) -> list[Job]:
    return list(Job.objects.filter(session_id=session_id).order_by("number"))


def _second_card_after_own_words(
    producer: ScriptedProducer, link: str, api: APIClient, session_id: str, words: str
) -> PlanCard:
    """Card 1 is answered with words alone; the Producer answers with a new Ideas card."""
    _card_shown(producer, link)
    first = PlanCard.objects.get()
    producer.fake_model.respond("produce", NEW_CARD)
    sent = _answer(api, session_id, first.pk, choices={}, idea=words)
    assert sent.status_code == 201, sent.json()
    second = PlanCard.objects.order_by("pk").last()
    assert second is not None and second.pk != first.pk
    return second


def _conversation() -> str:
    """Everything the Producer was given on its latest turn."""
    return str(given_to_the_producer(producer_turns()))


@pytest.mark.parametrize("ticked", [[0, 1, 2], [1]])
def test_ticks_on_a_new_card_reuse_the_ad_the_owners_words_left_empty(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    ticked: list[int],
) -> None:
    second = _second_card_after_own_words(producer, product_page_url, api, session_id, AGAIN)
    [draft] = _ads(session_id)
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, second.pk, ideas=ticked, choices={})

    assert sent.status_code == 201, sent.json()
    ads = _ads(session_id)
    assert [ad.number for ad in ads] == list(range(1, len(ticked) + 1))
    assert ads[0].pk == draft.pk
    assert [ad.chosen_plan and ad.chosen_plan["idea"]["title"] for ad in ads] == [
        IDEAS[index]["title"] for index in ticked
    ]
    second.refresh_from_db()
    assert second.answer is not None
    if len(ticked) > 1:
        assert second.answer["ads"] == [1, 2, 3]
    told = _conversation()
    if len(ticked) > 1:
        for number, index in enumerate(ticked, start=1):
            assert f"Ad {number}: I'll make “{IDEAS[index]['title']}”" in told
    assert f"Ad {len(ticked) + 1}" not in told
    # The words stay where they were sent: in card 1's answer and in the chat.
    first = PlanCard.objects.order_by("pk").first()
    assert first is not None and first.answer and first.answer["idea"] == AGAIN


def test_own_words_again_on_the_new_card_keep_one_ad_with_the_newer_words(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    second = _second_card_after_own_words(producer, product_page_url, api, session_id, AGAIN)
    newer = "Someone opens it on a train platform."
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, second.pk, choices={}, idea=newer)

    assert sent.status_code == 201, sent.json()
    [ad] = _ads(session_id)
    assert ad.number == 1
    assert ad.chosen_plan and ad.chosen_plan["owner_idea"] == newer
    assert ad.chosen_plan["idea"] is None


def _own_idea_taken(
    producer: ScriptedProducer, link: str, api: APIClient, session_id: str
) -> dict[str, Any]:
    _card_shown(producer, link)
    first = PlanCard.objects.get()
    producer.fake_model.respond(
        "produce", turn(calls=[_take(idea_number=2)]), turn(says="Planning it now.")
    )
    sent = _answer(api, session_id, first.pk, choices={}, idea="the second one")
    assert sent.status_code == 201, sent.json()
    [ad] = _ads(session_id)
    chosen: dict[str, Any] | None = ad.chosen_plan
    assert chosen is not None
    return chosen


def test_an_own_idea_the_producer_takes_still_goes_to_ad_one(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    chosen = _own_idea_taken(producer, product_page_url, api, session_id)

    assert chosen["idea"]["title"] == IDEAS[1]["title"]


def test_the_idle_check_names_only_the_ads_the_owner_ticked(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: SettingsWrapper,
) -> None:
    second = _second_card_after_own_words(producer, product_page_url, api, session_id, AGAIN)
    settings.PRODUCER_MOST_NUDGES = 1
    producer.fake_model.respond("produce", turn(says="On it."), turn(says="Planning them."))

    sent = _answer(api, session_id, second.pk, ideas=[0, 1, 2], choices={})

    assert sent.status_code == 201, sent.json()
    [nudge] = SystemNote.objects.filter(session_id=session_id, kind=SystemNote.Kind.NUDGE)
    assert nudge.text.startswith("Ad 1's plan, ad 2's plan and ad 3's plan aren't made yet.")
    assert "ad 4" not in nudge.text


def test_a_named_ad_holding_only_words_is_used_by_a_take_while_a_new_card_is_open(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _second_card_after_own_words(producer, product_page_url, api, session_id, AGAIN)

    producer.told(
        "Make the second one.",
        turn(calls=[_take(idea_number=2, ad=1)]),
        turn(says="Planning it now."),
    )

    [ad] = _ads(session_id)
    assert ad.chosen_plan and ad.chosen_plan["idea"]["title"] == IDEAS[1]["title"]
    assert not [said for said in results_of("take_owners_idea") if "already has work" in said]


def test_an_ad_still_being_planned_from_the_owners_words_is_not_reused(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    second = _second_card_after_own_words(producer, product_page_url, api, session_id, AGAIN)
    # A plan the Producer asked for from the owner's words has not finished saving.
    ToolCall.objects.create(
        session_id=session_id,
        agent="producer",
        tool="write_plan",
        call_id="planning-from-the-words",
        arguments={"ad": 1},
        started_at=timezone.now(),
    )
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, second.pk, ideas=[2], choices={})

    assert sent.status_code == 201, sent.json()
    ads = _ads(session_id)
    assert [ad.number for ad in ads] == [1, 2]
    assert ads[0].chosen_plan and ads[0].chosen_plan["owner_idea"] == AGAIN
    assert ads[1].chosen_plan and ads[1].chosen_plan["idea"]["title"] == IDEAS[2]["title"]


def _made_scene(job: Job) -> None:
    Scene.objects.create(job=job, number=1, line="")


def _made_item(job: Job) -> None:
    ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.CLIP)


@pytest.mark.parametrize("work", [_made_scene, _made_item])
def test_an_ad_with_words_and_work_is_not_reused_by_a_later_card(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    work: Any,
) -> None:
    second = _second_card_after_own_words(producer, product_page_url, api, session_id, AGAIN)
    [ad] = _ads(session_id)
    work(ad)
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, second.pk, ideas=[2], choices={})

    assert sent.status_code == 201, sent.json()
    ads = _ads(session_id)
    assert [ad.number for ad in ads] == [1, 2]
    assert ads[1].chosen_plan and ads[1].chosen_plan["idea"]["title"] == IDEAS[2]["title"]


def test_an_ad_with_an_accepted_idea_is_not_reused_by_a_later_card(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _own_idea_taken(producer, product_page_url, api, session_id)
    producer.told("Give me more ideas.", NEW_CARD)
    second = PlanCard.objects.order_by("pk").last()
    assert second is not None and second.answered_at is None
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, second.pk, ideas=[2], choices={})

    assert sent.status_code == 201, sent.json()
    ads = _ads(session_id)
    assert [ad.number for ad in ads] == [1, 2]
    assert [ad.chosen_plan and ad.chosen_plan["idea"]["title"] for ad in ads] == [
        IDEAS[1]["title"],
        IDEAS[2]["title"],
    ]
