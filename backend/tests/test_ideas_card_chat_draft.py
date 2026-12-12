"""The Ideas card's answers are kept when the owner writes in the chat instead of using the
card, and when the agent shows a whole new card asking the same questions (#1411)."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from gateway.fake import turn
from jobs.models import Job, PlanCard

from .conftest import ScriptedProducer, chat
from .test_ideas_card_change import FROST_AT_NIGHT, _cards, _rewrites
from .test_ideas_card_kept_answers import TWO_QUESTIONS, _shown_with_two_questions
from .test_plan_card import _answer, _card_shown

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

DRAFT: dict[str, Any] = {
    "ideas": [0, 2],
    "idea": "A grandmother knits one",
    "answers": {"question_1": "A soft voice"},
    "choices": {"question_1": 0, "length": 1},
    "answered": ["question_1", "length"],
    "own_ticks": True,
}


def _save_draft(api: APIClient, session_id: str, card: int, **sent: Any) -> Any:
    return api.put(f"/api/sessions/{session_id}/plan-cards/{card}/draft/", sent, format="json")


def _new_card(*questions: dict[str, Any]) -> Any:
    return turn(
        calls=[
            (
                "show_plan_card",
                {**TWO_QUESTIONS, "questions": list(questions), "why": "New ideas asked."},
            )
        ]
    )


VOICE_OVER = {
    "asks": "Use voice-over?",
    "choices": ["Yes", "No"],
    "pick": 1,
    "product_options": None,
}


def test_the_draft_is_kept_on_the_open_card_and_nothing_else_happens(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)
    before = chat(api, session_id)
    calls = ToolCall.objects.count()

    saved = _save_draft(api, session_id, card.pk, **DRAFT)

    assert saved.status_code == 204, saved.content
    [shown] = _cards(api, session_id)
    assert shown["state"] == "open"
    assert shown["ticked"] == [0, 2]
    assert shown["own_idea"] == "A grandmother knits one"
    assert shown["typed"] == {"question_1": "A soft voice"}
    assert shown["chosen"] == {"question_1": 0, "length": 1}
    assert shown["answered"] == ["length", "question_1"]
    assert shown["own_ticks"] is True
    assert chat(api, session_id) == before
    assert ToolCall.objects.count() == calls


@pytest.mark.parametrize("state", ["answered", "replaced"])
def test_a_draft_for_a_closed_card_is_refused_and_changes_nothing(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str, state: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)
    if state == "answered":
        producer.fake_model.respond("produce", turn(says="On it."))
        assert _answer(api, session_id, card.pk, ideas=[0]).status_code == 201
    else:
        PlanCard.objects.filter(pk=card.pk).update(replaced_at="2026-12-08T00:00:00Z")
    before = chat(api, session_id)
    stored = PlanCard.objects.get(pk=card.pk).card

    saved = _save_draft(api, session_id, card.pk, **DRAFT)

    assert saved.status_code == 409
    assert PlanCard.objects.get(pk=card.pk).card == stored
    assert chat(api, session_id) == before


def test_a_change_asked_in_the_chat_keeps_the_saved_draft(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)
    assert _save_draft(api, session_id, card.pk, **DRAFT).status_code == 204

    producer.told("Make the second idea at night.", _rewrites((2, FROST_AT_NIGHT)))

    shown = _cards(api, session_id)[-1]
    assert shown["state"] == "open"
    assert shown["ticked"] == [0, 1, 2]
    assert shown["own_idea"] == "A grandmother knits one"
    assert shown["typed"] == {"question_1": "A soft voice"}
    assert shown["chosen"] == {"question_1": 0, "length": 1}
    assert shown["answered"] == ["length", "question_1"]


def test_a_whole_new_card_keeps_the_answers_to_the_same_questions_only(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)
    assert _save_draft(api, session_id, card.pk, **DRAFT).status_code == 204
    hand = {"asks": "Show a hand?", "choices": ["Yes", "No"], "pick": 1, "product_options": None}

    producer.told("Give me three new ideas.", _new_card(hand, VOICE_OVER))

    shown = _cards(api, session_id)[-1]
    asked = {q["asks"]: q["key"] for q in shown["questions"]}
    assert asked["Use voice-over?"] == "question_2"
    assert shown["state"] == "open"
    assert shown["chosen"] == {"question_2": 0, "length": 1}
    assert shown["typed"] == {"question_2": "A soft voice"}
    assert shown["answered"] == ["length", "question_2"]
    assert shown["answers_kept"] is True
    # The ideas are new: no tick and no own-idea words ride along.
    assert shown["ticked"] is None
    assert shown["own_idea"] == ""
    assert not any(choice.get("changed") for choice in shown["questions"][0]["choices"])


def test_a_question_that_differs_in_any_word_is_asked_fresh(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)
    assert (
        _save_draft(
            api,
            session_id,
            card.pk,
            ideas=[0],
            choices={"question_1": 0},
            answered=["question_1"],
            own_ticks=True,
        ).status_code
        == 204
    )
    reworded = {**VOICE_OVER, "asks": "Use a voice-over?"}
    rechosen = {**VOICE_OVER, "choices": ["Yes", "No", "Only music"]}

    producer.told("Give me three new ideas.", _new_card(reworded, rechosen))

    shown = _cards(api, session_id)[-1]
    assert shown["chosen"] == {}
    assert shown["typed"] == {}
    assert shown["answered"] == []
    assert shown["answers_kept"] is False


def test_a_new_card_over_an_open_card_without_a_draft_starts_as_before(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _shown_with_two_questions(producer, product_page_url)

    producer.told("Give me three new ideas.", _new_card(VOICE_OVER))

    first, shown = _cards(api, session_id)
    for card in (first, shown):
        assert card["ticked"] is None
        assert card["chosen"] == {}
        assert card["answered"] == []
        assert card["answers_kept"] is False
    assert "owner_draft" not in PlanCard.objects.latest("pk").card


def test_a_first_card_has_no_kept_answers(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=TWO_QUESTIONS)

    [shown] = _cards(api, session_id)
    assert shown["answers_kept"] is False
    assert "owner_draft" not in PlanCard.objects.get().card


def test_an_untouched_question_keeps_the_new_cards_own_pick(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)
    # The page sends every choice it shows, the agent's untouched picks too.
    untouched = {"ideas": [0], "choices": {"question_1": 1}, "answered": [], "own_ticks": False}
    assert _save_draft(api, session_id, card.pk, **untouched).status_code == 204

    producer.told("Give me three new ideas.", _new_card({**VOICE_OVER, "pick": 1}))

    shown = _cards(api, session_id)[-1]
    voice_over = next(q for q in shown["questions"] if q["asks"] == "Use voice-over?")
    assert voice_over["pick"] == 0
    assert shown["chosen"] == {}
    assert shown["answered"] == []
    assert shown["answers_kept"] is False


def test_a_draft_naming_an_idea_the_card_has_not_got_is_refused(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)
    stored = PlanCard.objects.get(pk=card.pk).card

    saved = _save_draft(api, session_id, card.pk, ideas=[9])

    assert saved.status_code == 400
    assert PlanCard.objects.get(pk=card.pk).card == stored


def test_later_questions_left_untapped_are_answered_in_the_chat(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)
    # The owner taps nothing: the page saves the card as shown, then sends their words.
    untouched = {"ideas": [0], "choices": {"question_1": 1}, "answered": [], "own_ticks": False}
    assert _save_draft(api, session_id, card.pk, **untouched).status_code == 204

    producer.told(
        "Make the first idea, 30 seconds, with a voice-over.",
        (
            "take_owners_idea",
            {
                "idea": None,
                "idea_number": 1,
                "option_named": "",
                "question_answers": [
                    {"question": "length", "choice": 3},
                    {"question": 1, "choice": 1},
                ],
            },
        ),
        "Planning it now.",
    )

    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.chosen_plan is not None
    assert ad.target_seconds == 30
    assert ad.chosen_plan["question_1"] == "Yes"


def test_an_empty_draft_is_kept_and_its_questions_are_asked_as_normal(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _shown_with_two_questions(producer, product_page_url)

    saved = _save_draft(api, session_id, card.pk, ideas=[], choices={}, answered=[])

    assert saved.status_code == 204, saved.content
    producer.told("Make the second idea at night.", _rewrites((2, FROST_AT_NIGHT)))
    shown = _cards(api, session_id)[-1]
    assert shown["ticked"] == [1]
    assert shown["chosen"] == {}
    assert shown["answered"] == []
