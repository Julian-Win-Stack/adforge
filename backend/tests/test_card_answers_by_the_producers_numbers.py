"""The Producer's typed answers reach the card's questions it wrote, by its own numbers, beside
the length question the card adds; an option named two ways in one call saves neither; an
option named in the owner's words matches; and a length the owner gave after their link skips
the card's length question. The Producer is scripted and the model faked."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from chat import messages
from chat.models import Message, Session
from gateway.fake import turn
from jobs import plan_edits, product_options
from jobs.models import Job, PlanCard

from .conftest import READABLE, ScriptedProducer, results_of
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


def _take(option_named: str, *answers: tuple[int | str, int]) -> tuple[str, dict[str, Any]]:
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


def _plan_cards(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    shown = [m["plan_card"] for m in api.get(f"/api/sessions/{session_id}/messages/").json()]
    return [card for card in shown if card]


def test_the_producers_question_numbers_reach_the_questions_it_wrote(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)
    # The card adds its length question before the Producer's own questions.
    keys = [question["key"] for question in _the_card(api, session_id)["questions"]]
    assert keys == ["plan", "length", "question_1", "question_2"]

    # Its question 2 is the hand; counting the length question made it the stone question, so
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


def test_the_length_answer_reaches_the_length_question(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)
    card = PlanCard.objects.get()
    length = next(q for q in card.card["questions"] if q["key"] == "length")
    assert len(length["seconds"]) >= 2

    producer.told("The second length please", _take("", ("length", 2)), "Planning it.")

    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.chosen_plan is not None
    assert ad.chosen_plan["target_seconds"] == length["seconds"][1]


@pytest.mark.parametrize(
    ("answers", "refused"),
    [
        (
            [(3, 1)],
            'the card has no question 3: your questions on it are 1, 2, and "length" for its '
            "length.",
        ),
        ([(2, 3)], "question 2 has choices 1 to 2."),
        ([(2, 1), (2, 2)], "question 2 was answered twice."),
    ],
    ids=["no such question", "choice out of range", "answered twice"],
)
def test_an_answer_the_card_cannot_take_is_refused(
    answers: list[tuple[int, int]],
    refused: str,
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)

    producer.told("Show a hand", _take("", *answers), "Fixing it.")

    [result] = results_of("take_owners_idea")
    assert refused in result
    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.chosen_plan is None


def test_a_card_without_a_length_question_lists_only_the_producers_numbers(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    card = {**CARD, "ideas": [at_length(idea, 10) for idea in IDEAS]}
    _card_shown(producer, product_page_url, card=card)
    producer.told(
        "Plan a 10-second vertical video",
        turn(calls=[("show_plan_card", {**card, "why": "The owner gave a length."})]),
    )

    producer.told("Go", _take("", (1, 1)), "Fixing it.")

    [result] = results_of("take_owners_idea")
    assert "the card has no question 1: your questions on it are none." in result


def test_an_option_named_one_way_and_answered_another_saves_neither(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)

    producer.told("Rose quartz please", _take("Rose quartz", (1, 1)), "Fixing it.")

    [result] = results_of("take_owners_idea")
    assert (
        "option_named is 'Rose quartz' but your answer to the option question chooses 'Jade'. "
        "Nothing was saved. Give the option the owner chose once, the same in both, or in one "
        "of them only."
    ) in result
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
    assert ad.chosen_plan[product_options.OPTION_IN_WORDS] is True


def test_words_that_name_no_option_are_still_refused(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
) -> None:
    _card_with_stones(producer, labelled_page)

    producer.told("A green one", _take("a green one"), "Fixing it.")

    [result] = results_of("take_owners_idea")
    assert "'a green one' is not one of the page's product options." in result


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


def test_an_option_tapped_on_the_card_is_told_as_a_tap(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)
    card = _the_card(api, session_id)
    producer.fake_model.respond(
        "produce", turn(calls=[_write_plan(product_option="Jade")]), turn(says="Ok.")
    )

    answered = _answer(api, session_id, card["id"], choices={"plan": 0, "question_1": 1})
    assert answered.status_code == 201, answered.json()

    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.chosen_plan is not None
    assert product_options.OPTION_IN_WORDS not in ad.chosen_plan
    [refused] = results_of("write_plan")
    assert 'The shop owner chose "Rose quartz" on the plan card.' in refused


@pytest.mark.parametrize(
    ("words", "option"),
    [
        ('With 18" snake chain. No price, just the name and shop', '18" Snake Chain'),
        ("with 18” snake chain", '18" Snake Chain'),
        ("pendant only please", "Pendant Only"),
        ('18" snake chain and the 20" one', '18" Snake Chain'),
        ('18" Snake Chain or 20" Snake Chain', ""),
        ("a longer chain", ""),
        ("with 18'' snake chain", '18" Snake Chain'),
        ("PENDANT   ONLY", "Pendant Only"),
        ("pendant onlyx", ""),
    ],
)
def test_the_option_named_in_words(words: str, option: str) -> None:
    options = ["Pendant Only", '18" Snake Chain', '20" Snake Chain']
    assert product_options.named_in_words(options, words) == option


def test_a_shorter_option_name_inside_a_longer_one_counts_as_the_longer() -> None:
    options = ["Chain", "Long Chain"]
    assert product_options.named_in_words(options, "the long chain please") == "Long Chain"


def test_a_length_given_after_the_link_skips_the_cards_length_question(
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

    latest = _plan_cards(api, session_id)[-1]
    assert [question["key"] for question in latest["questions"]] == ["plan"]
    producer.fake_model.respond("produce", turn(says="On it."))
    answered = _answer(api, session_id, latest["id"], choices={"plan": 0})
    assert answered.status_code == 201, answered.json()
    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.target_seconds == 10
    assert ad.chosen_plan is not None and ad.chosen_plan["idea"]["seconds"] == 10


def test_a_length_given_with_the_link_still_skips_the_length_question(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = {**CARD, "ideas": [at_length(idea, 20) for idea in IDEAS]}
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make a 20-second ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None, "why": "To start."}),
        turn(calls=[("show_plan_card", {**card, "why": "The page is read."})]),
    )

    shown = _the_card(api, session_id)
    assert [question["key"] for question in shown["questions"]] == ["plan"]


def test_a_pasted_page_that_names_a_length_does_not_set_it(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = {**CARD, "ideas": [at_length(idea, 10) for idea in IDEAS]}
    _card_shown(producer, product_page_url, card=card)
    messages.add(
        Session.objects.get(pk=session_id),
        role=Message.Role.USER,
        text="Watch our 30 second video. I want 30 seconds for this ad.",
        pasted_page=True,
    )

    producer.told(
        "Show me the ideas again",
        turn(calls=[("show_plan_card", {**card, "why": "Asked again."})]),
    )

    latest = _plan_cards(api, session_id)[-1]
    assert [question["key"] for question in latest["questions"]] == ["plan", "length"]


def test_a_question_code_drops_keeps_the_producers_numbers_for_the_rest(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    blank = {"asks": "", "choices": ["Yes"], "pick": 1, "product_options": None}
    card = {**_option_card(WHICH_STONE), "questions": [blank, WHICH_STONE, SHOW_A_HAND]}
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", {**card, "why": "Read."})]),
    )
    keys = [question["key"] for question in _the_card(api, session_id)["questions"]]
    assert keys == ["plan", "length", "question_2", "question_3"]

    producer.told("Rose quartz, and show a hand", _take("", (2, 2), (3, 1)), "Planning it.")

    [ad] = Job.objects.filter(session_id=session_id)
    assert ad.chosen_plan is not None
    assert ad.chosen_plan["product_option"] == "Rose quartz"
    assert ad.chosen_plan["question_3"] == "Yes"


def test_an_option_named_with_no_card_is_told_as_their_words(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
) -> None:
    _read_with_options(producer, labelled_page, ["Jade", "Rose quartz"])
    own_idea = {
        "title": "A calm morning",
        "kind": "Product in use",
        "built_on": "The stone's colour in morning light.",
        "why": "The owner asked for it.",
        "opens": "A hand lifts the pendant from a dish.",
        "story": "Someone gets ready slowly.",
        "seconds": 15,
    }
    producer.told(
        "Make one with rose quartz, someone getting ready slowly",
        (
            "take_owners_idea",
            {"idea": own_idea, "idea_number": None, "option_named": "rose quartz"},
        ),
        "Planning it.",
    )
    [take] = results_of("take_owners_idea")
    assert not take.startswith("Refused"), take
    ad = Job.objects.get()
    assert ad.chosen_plan is not None
    assert ad.chosen_plan[product_options.OPTION_IN_WORDS] is True

    producer.told("Plan it", _write_plan(product_option="Jade"), "Fixing it.")

    [refused] = results_of("write_plan")
    assert 'The shop owner chose "Rose quartz" in their words.' in refused


def test_a_tap_that_stands_over_a_typed_option_is_not_told_as_their_words(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    _card_with_stones(producer, labelled_page)
    card = _the_card(api, session_id)
    producer.fake_model.respond(
        "produce", turn(calls=[_take("Rose quartz")]), turn(says="Planning it.")
    )

    # The owner taps Jade on the card; the Producer names another option for the same ad.
    answered = _answer(api, session_id, card["id"], choices={"plan": 0, "question_1": 0})
    assert answered.status_code == 201, answered.json()

    ads = Job.objects.filter(session_id=session_id)
    assert results_of("take_owners_idea")
    assert [(ad.chosen_plan or {}).get("product_option") for ad in ads] == ["Jade", "Jade"]
    assert not any(product_options.OPTION_IN_WORDS in (ad.chosen_plan or {}) for ad in ads)


def test_the_latest_of_two_lengths_the_owner_gave_is_the_one_kept(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = {**CARD, "ideas": [at_length(idea, 15) for idea in IDEAS]}
    _card_shown(producer, product_page_url, card=card)
    at_ten = {**CARD, "ideas": [at_length(idea, 10) for idea in IDEAS]}
    producer.told(
        "Plan a 10-second vertical video",
        turn(calls=[("show_plan_card", {**card, "why": "First length."})]),
        turn(calls=[("show_plan_card", {**at_ten, "why": "At their 10 seconds."})]),
    )
    producer.told(
        "Actually make a 15 second video",
        turn(calls=[("show_plan_card", {**card, "why": "The owner changed the length."})]),
    )

    [first_refusal] = [r for r in results_of("show_plan_card") if r.startswith("Refused")][:1]
    assert "asked for 10" in first_refusal
    latest = _plan_cards(api, session_id)[-1]
    assert [question["key"] for question in latest["questions"]] == ["plan"]
    assert [idea["seconds"] for idea in latest["questions"][0]["choices"]] == [15, 15, 15]


def test_a_plan_edit_tells_an_option_from_words_as_their_words(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811
) -> None:
    _card_with_stones(producer, labelled_page)
    producer.told("Rose quartz please", _take("Rose quartz"), "Planning it.")
    ad = Job.objects.get()
    # A saved plan whose option differs from the owner's, as an edit checks it.
    ad.product_option = "Jade"
    ad.save(update_fields=["product_option"])

    with pytest.raises(plan_edits.CantEdit, match='chose "Rose quartz" in their words.'):
        plan_edits._check_form(ad, [])
