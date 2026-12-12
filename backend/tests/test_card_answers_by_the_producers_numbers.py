"""The Producer's typed answers reach the card's questions it wrote, by its own numbers, beside
the length step the card adds; an option named twice two ways saves neither; an option named in
the owner's words matches; and a length the owner gave after their link skips the length step.
The Producer is scripted and the model faked."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import turn
from jobs import product_options
from jobs.models import Job

from .conftest import ScriptedProducer, results_of
from .test_picker_labels import labelled_page  # noqa: F401 (a fixture)
from .test_plan_card import (
    CARD,
    IDEAS,
    WHICH_STONE,
    _answer,
    _card_shown,
    _option_card,
    _read_with_options,
    _the_card,
    _write_plan,
    at_length,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

SHOW_A_HAND = {"asks": "Show a hand?", "choices": ["Yes", "No"], "pick": 2, "product_options": None}
# As the Producer wrote it: its question 1 picks the stone, its question 2 asks about a hand.
STONE_THEN_HAND = {**_option_card(WHICH_STONE), "questions": [WHICH_STONE, SHOW_A_HAND]}


def _take(option_named: str, *answers: tuple[int, int]) -> tuple[str, dict[str, Any]]:
    return (
        "take_owners_idea",
        {
            "idea": None,
            "idea_number": 1,
            "option_named": option_named,
            "question_answers": [
                {"question": question, "choice": choice} for question, choice in answers
            ],
        },
    )


def _card_with_stones(producer: ScriptedProducer, link: str) -> None:
    _read_with_options(
        producer,
        link,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", {**STONE_THEN_HAND, "why": "Read."})]),
    )


def test_the_producers_question_numbers_reach_the_questions_it_wrote(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)
    # The card adds its length step before the Producer's own questions.
    keys = [question["key"] for question in _the_card(api, session_id)["questions"]]
    assert keys == ["plan", "length", "question_1", "question_2"]

    # Its question 2 is the hand; counting the length step made it the stone question, so
    # "choice 1" chose Jade and dropped the option the owner named.
    producer.told(
        "With rose quartz, and show a hand. No price, just the name and shop",
        _take("Rose quartz", (1, 2), (2, 1)),
        "Planning it.",
    )

    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.chosen_plan is not None
    assert ad.chosen_plan["product_option"] == "Rose quartz"
    assert ad.chosen_plan["question_2"] == "Yes"
    assert ad.chosen_plan[product_options.OPTION_IN_WORDS] is True


def test_an_option_named_one_way_and_answered_another_saves_neither(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)

    producer.told("Rose quartz please", _take("Rose quartz", (1, 1)), "Fixing it.")

    [result] = results_of("take_owners_idea")
    assert "option_named is 'Rose quartz'" in result and "chooses 'Jade'" in result
    assert "Nothing was saved" in result
    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.chosen_plan is None


def test_an_option_named_inside_the_owners_words_matches(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)

    producer.told(
        "With ROSE QUARTZ. No price, just the name and shop",
        _take("With ROSE QUARTZ. No price, just the name and shop"),
        "Planning it.",
    )

    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.chosen_plan is not None
    assert ad.chosen_plan["product_option"] == "Rose quartz"


def test_an_option_from_the_owners_words_is_not_told_as_a_tap_on_the_card(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
) -> None:
    _card_with_stones(producer, labelled_page)
    producer.told("Rose quartz please", _take("Rose quartz"), "Planning it.")

    producer.told("Plan it", _write_plan(product_option="Jade"), "Fixing it.")

    [refused] = results_of("write_plan")
    assert 'The shop owner chose "Rose quartz" in their words.' in refused
    assert "on the plan card" not in refused


@pytest.mark.parametrize(
    ("words", "option"),
    [
        ('With 18" snake chain. No price, just the name and shop', '18" Snake Chain'),
        ("with 18” snake chain", '18" Snake Chain'),
        ("pendant only please", "Pendant Only"),
        ('18" snake chain and the 20" one', '18" Snake Chain'),
        ('18" Snake Chain or 20" Snake Chain', ""),
        ("a longer chain", ""),
    ],
)
def test_the_option_named_in_words(words: str, option: str) -> None:
    options = ["Pendant Only", '18" Snake Chain', '20" Snake Chain']
    assert product_options.named_in_words(options, words) == option


def test_a_length_given_after_the_link_skips_the_cards_length_step(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = {**CARD, "ideas": [at_length(idea, 10) for idea in IDEAS]}
    _card_shown(producer, product_page_url, card=card)
    first = _the_card(api, session_id)
    assert [question["key"] for question in first["questions"]] == ["plan", "length"]

    producer.told(
        "Plan a 10-second vertical video",
        turn(calls=[("show_plan_card", {**card, "why": "The owner gave a length."})]),
    )

    shown = [m["plan_card"] for m in api.get(f"/api/sessions/{session_id}/messages/").json()]
    latest = [card for card in shown if card][-1]
    assert [question["key"] for question in latest["questions"]] == ["plan"]
    producer.fake_model.respond("produce", turn(says="On it."))
    answered = _answer(api, session_id, latest["id"], choices={"plan": 0})
    assert answered.status_code == 201, answered.json()
    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.target_seconds == 10
    assert ad.chosen_plan is not None and ad.chosen_plan["idea"]["seconds"] == 10
