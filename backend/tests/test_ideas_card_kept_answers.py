"""The owner's ticks, tapped choices and answered questions ride onto the card that comes back
after "Update the ideas" (#1410)."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents import plan_card
from agents.models import ToolCall
from gateway.fake import turn
from jobs.models import PlanCard

from .conftest import ScriptedProducer
from .test_ideas_card_change import FROST_AT_NIGHT, MOTHER, _cards, _change, _rewrites
from .test_ideas_card_look import LOOK_CARD
from .test_plan_card import _answer, _card_shown

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

# Two questions after the ideas: the length step and the agent's own question.
TWO_QUESTIONS: dict[str, Any] = {
    **LOOK_CARD,
    "questions": [
        {"asks": "Use voice-over?", "choices": ["Yes", "No"], "pick": 1, "product_options": None}
    ],
}


def _shown_with_two_questions(producer: ScriptedProducer, link: str) -> PlanCard:
    _card_shown(producer, link, card=TWO_QUESTIONS)
    card = PlanCard.objects.get()
    assert [q["key"] for q in card.card["questions"]] == ["plan", "length", "question_1"]
    return card


def test_the_agents_untouched_tick_is_dropped_and_the_tapped_answer_is_kept(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    old = _shown_with_two_questions(producer, product_page_url)
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(
        api,
        session_id,
        old.pk,
        notes={"1": "At night."},
        ideas=[0],
        own_ticks=False,
        choices={"question_1": 1},
        answered=["question_1"],
    )

    assert sent.status_code == 201, sent.json()
    [_, shown] = _cards(api, session_id)
    assert shown["ticked"] == [1]
    assert shown["own_ticks"] is True
    assert shown["chosen"] == {"question_1": 1}
    assert shown["answered"] == ["question_1"]


def test_the_owners_own_ticks_stay_beside_the_rewritten_idea(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    old = _shown_with_two_questions(producer, product_page_url)
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(api, session_id, old.pk, notes={"1": "At night."}, ideas=[0, 2], own_ticks=True)

    assert sent.status_code == 201, sent.json()
    assert _cards(api, session_id)[-1]["ticked"] == [0, 1, 2]


def test_a_draft_without_the_own_ticks_field_counts_its_ticks_as_the_owners(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    old = _shown_with_two_questions(producer, product_page_url)
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(api, session_id, old.pk, notes={"1": "At night."}, ideas=[0])

    assert sent.status_code == 201, sent.json()
    assert _cards(api, session_id)[-1]["ticked"] == [0, 1]


def test_a_choice_the_card_has_not_got_is_dropped_and_the_rest_kept(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    old = _shown_with_two_questions(producer, product_page_url)
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(
        api,
        session_id,
        old.pk,
        notes={"1": "At night."},
        ideas=[1],
        own_ticks=True,
        choices={"question_1": 5, "question_9": 0, "plan": 0, "length": 0, "length ": -1},
        answered=["question_9", "plan", "length"],
    )

    assert sent.status_code == 201, sent.json()
    shown = _cards(api, session_id)[-1]
    assert shown["chosen"] == {"length": 0}
    assert shown["answered"] == ["length"]


def test_a_change_asked_in_the_chat_ticks_the_rewritten_idea(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _shown_with_two_questions(producer, product_page_url)

    producer.told("Make the second idea at night.", _rewrites((2, FROST_AT_NIGHT)))

    shown = _cards(api, session_id)[-1]
    assert shown["state"] == "open"
    assert shown["ticked"] == [1]
    assert shown["chosen"] == {}
    assert shown["answered"] == []


def test_a_second_round_of_notes_keeps_the_first_rounds_answers(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    old = _shown_with_two_questions(producer, product_page_url)
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))
    _change(
        api,
        session_id,
        old.pk,
        notes={"1": "At night."},
        ideas=[0],
        own_ticks=False,
        choices={"question_1": 1},
        answered=["question_1"],
        answers={"question_1": "Only music"},
    )
    second = PlanCard.objects.latest("pk")
    producer.fake_model.respond("produce", _rewrites((1, MOTHER)))

    sent = _change(
        api,
        session_id,
        second.pk,
        notes={"0": "A mother instead."},
        ideas=[1],
        own_ticks=True,
        choices={"length": 1},
        answered=["length"],
        # The page sends back the typed answers it restored, as it always has.
        answers={"question_1": "Only music"},
    )

    assert sent.status_code == 201, sent.json()
    shown = _cards(api, session_id)[-1]
    # Idea 2, ticked by code in round 1, was shown ticked in full and left: it stays.
    assert shown["ticked"] == [0, 1]
    assert shown["chosen"] == {"question_1": 1, "length": 1}
    assert shown["answered"] == ["length", "question_1"]
    assert shown["typed"] == {"question_1": "Only music"}


def test_a_go_from_the_card_that_comes_back_uses_the_kept_choices(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    old = _shown_with_two_questions(producer, product_page_url)
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))
    _change(
        api,
        session_id,
        old.pk,
        notes={"1": "At night."},
        ideas=[0],
        own_ticks=False,
        choices={"question_1": 0},
        answered=["question_1"],
    )
    shown = _cards(api, session_id)[-1]
    producer.fake_model.respond("produce", turn(says="On it."))

    # The page sends the kept choices as if the owner had stepped through them.
    sent = _answer(api, session_id, shown["id"], ideas=shown["ticked"], choices=shown["chosen"])

    assert sent.status_code == 201, sent.json()
    answer = PlanCard.objects.get(pk=shown["id"]).answer or {}
    assert answer["plan"] == [1]
    assert answer["question_1"] == 0


def test_the_producer_is_told_the_answers_are_kept(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    old = _shown_with_two_questions(producer, product_page_url)
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    _change(api, session_id, old.pk, notes={"1": "At night."}, ideas=[0], own_ticks=False)

    result = ToolCall.objects.get(tool="change_ideas").result
    assert plan_card.KEPT_ON_CARD in result
