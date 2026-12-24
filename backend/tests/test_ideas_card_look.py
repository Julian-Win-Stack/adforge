"""The Ideas card shows each whole ad in short lines the owner can scan (#1257, #1347)."""

import copy
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents import plan_card
from agents.models import ToolCall
from gateway.fake import turn
from jobs.models import PlanCard

from .conftest import ScriptedProducer, chat, given_to_the_producer
from .test_plan_card import CARD, OWNER_IDEA, STORY_BOXES, _answer, _card_shown, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _idea(title: str, sentence: str, feeling: str, shots: list[str]) -> dict[str, Any]:
    return {
        "who_in_it": "Father and daughter, faces shown",
        "sells": "a gift that keeps her warm",
        "kind": "Gift moment",
        "title": title,
        **STORY_BOXES,
        "story": " ".join(shots),
        "built_on": "It keeps someone warm on a cold trip.",
        "opens": sentence,
        "why": "A gift buyer can see the moment.",
        "reason_seen": f"The buyer sees how the scarf helps in {title}.",
        "special_shot": f"The final shot of {title} shows how the scarf fits.",
        "shots": [
            {
                "shows": shows,
                "product_where": "In the buyer's hands." if number == 1 else "Around the neck.",
                "differs_from_before": f"View {number} shows another part of the action.",
                "starts_from_photo": "none",
                "no_photo_because": "No library picture shows this action.",
                "spoken_words": 0,
                "seconds": 5,
            }
            for number, shows in enumerate(shots, start=1)
        ],
        "longer_adds": "You would also see it used again the next day.",
        "who_is_on_screen": "A father and his daughter.",
        "key_moment": "",
        "face_on_screen": "face_in_view",
        "spoken_lines": 0,
        "feeling": feeling,
    }


IDEAS = [
    _idea(
        "A scarf from Dad",
        "A father wraps the scarf around his daughter, and she pulls it close on the train.",
        "Someone is looking out for me.",
        [
            "Dad lifts the scarf out of a gift box on the bench.",
            "He loops it around his daughter twice and smooths it flat.",
            "On the train, she pulls the scarf up to her chin and smiles.",
        ],
    ),
    _idea(
        "First frost",
        "A walker steps out into the frost and keeps the scarf up all the way.",
        "Cold mornings stop being a problem.",
        [
            "A walker opens the front door to frost.",
            "She loops the scarf twice and steps out.",
            "At the bus stop, she breathes into the scarf and grins.",
        ],
    ),
    _idea(
        "Packed for the trip",
        "A traveller rolls the scarf into a small bag and wears it at the gate.",
        "It is ready whenever I need it.",
        [
            "A traveller rolls the scarf into a small bag.",
            "At the gate, she pulls it out and wraps up.",
            "She settles into her seat, warm.",
        ],
    ),
]
LOOK_CARD: dict[str, Any] = {**CARD, "ideas": IDEAS}


def test_the_card_shows_each_idea_as_a_name_a_sentence_a_facts_line_and_a_sells_line(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)

    card = _the_card(api, session_id)
    [ideas, *_] = card["questions"]
    for shown, idea in zip(ideas["choices"], IDEAS, strict=True):
        assert shown["title"] == idea["title"]
        assert shown["opens"] == idea["opens"]
        assert shown["facts"] == ["Father and daughter, faces shown", "No talking", "3 shots"]
        assert shown["sells"] == "a gift that keeps her warm"
        assert shown["shots"] == [{"shows": shot["shows"]} for shot in idea["shots"]]
        assert "feeling" not in shown
        for hidden in ("who_is_on_screen", "spoken_lines", "face_on_screen", "who_in_it"):
            assert hidden not in shown
    assert card["pick_why"] == LOOK_CARD["pick_why"]
    stored = PlanCard.objects.get(session_id=session_id).card["questions"][0]["choices"]
    assert [idea["feeling"] for idea in stored] == [idea["feeling"] for idea in IDEAS]
    assert [idea["kind"] for idea in stored] == [idea["kind"] for idea in IDEAS]


@pytest.mark.parametrize(
    ("boxes", "facts"),
    [
        ({"who_in_it": "Product only"}, ["Product only", "No talking", "3 shots"]),
        (
            {"who_in_it": "A hand and wrist, no face"},
            ["A hand and wrist, no face", "No talking", "3 shots"],
        ),
        ({"spoken_lines": 1}, ["Father and daughter, faces shown", "1 spoken line", "3 shots"]),
        ({"spoken_lines": 2}, ["Father and daughter, faces shown", "2 spoken lines", "3 shots"]),
        # The face box is about the main moment only: people elsewhere still show.
        (
            {"face_on_screen": "no_one", "who_in_it": "Mother and daughter, faces shown"},
            ["Mother and daughter, faces shown", "No talking", "3 shots"],
        ),
    ],
)
def test_the_facts_line_is_built_from_the_ideas_boxes(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    boxes: dict[str, Any],
    facts: list[str],
) -> None:
    ideas = [{**idea, **boxes} for idea in IDEAS]
    _card_shown(producer, product_page_url, card={**LOOK_CARD, "ideas": ideas})

    [ideas_shown, *_] = _the_card(api, session_id)["questions"]
    assert ideas_shown["choices"][0]["facts"] == facts


def test_a_blank_who_or_sells_line_shows_without_it_and_the_producer_is_told(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    ideas = [{**IDEAS[0], "who_in_it": " ", "sells": ""}, *IDEAS[1:]]
    _card_shown(producer, product_page_url, card={**LOOK_CARD, "ideas": ideas})

    [ideas_shown, *_] = _the_card(api, session_id)["questions"]
    first = ideas_shown["choices"][0]
    assert first["facts"] == ["No talking", "3 shots"]
    assert first["sells"] == IDEAS[0]["built_on"]
    answer = ToolCall.objects.get(tool="show_plan_card").result
    assert "The Ideas card is shown." in answer
    assert "idea 1's who_in_it was blank, so its facts line has no who" in answer
    assert "idea 1's sells was blank, so its Sells line shows built_on as written" in answer


def test_the_who_and_sells_lines_never_reach_the_later_steps(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="On it."))

    assert _answer(api, session_id, card_id, ideas=[0]).status_code == 201

    told = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert "Father and daughter" not in told and "a gift that keeps her warm" not in told
    card = PlanCard.objects.get(pk=card_id)
    before = PlanCard(card=copy.deepcopy(card.card), answer=card.answer)
    for idea in before.card["questions"][0]["choices"]:
        del idea["who_in_it"], idea["sells"]
    assert plan_card.for_producer(card) == plan_card.for_producer(before)


def test_an_older_whole_ad_card_without_the_new_lines_still_shows(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    saved = PlanCard.objects.get(session_id=session_id)
    for idea in saved.card["questions"][0]["choices"]:
        del idea["who_in_it"], idea["sells"]
    saved.save(update_fields=["card"])

    [ideas, *_] = _the_card(api, session_id)["questions"]
    assert ideas["choices"][0]["facts"] == ["No talking", "3 shots"]
    assert ideas["choices"][0]["sells"] == IDEAS[0]["built_on"]
    assert ideas["choices"][0]["title"] == IDEAS[0]["title"]


def test_after_the_go_each_ad_is_confirmed_with_its_own_sentence_and_the_producer_reads_its_shots(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="I'll make both."))

    assert _answer(api, session_id, card_id, ideas=[0, 2]).status_code == 201

    said = [text for role, text in chat(api, session_id) if role == "agent"]
    for number, index in ((1, 0), (2, 2)):
        idea = IDEAS[index]
        [message] = [text for text in said if text.startswith(f"Ad {number}: I'll make")]
        assert message.splitlines()[0].endswith("seconds.")
        assert message.splitlines()[1] == idea["opens"]
        assert not any(shot["shows"] in message for shot in idea["shots"])
        assert IDEAS[2 - index]["opens"] not in message
    told = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert LOOK_CARD["special"] in told
    for idea in (IDEAS[0], IDEAS[2]):
        assert f"The whole ad: {idea['opens']}" in told
        assert f"{idea['special_shot']} Keep that shot in the plan." in told
        for number, shot in enumerate(idea["shots"], start=1):
            assert f"{number}. {shot['shows']} (product: {shot['product_where']})" in told
            assert shot["differs_from_before"] not in told
    assert all(idea["reason_seen"] not in told for idea in IDEAS)
    assert IDEAS[1]["special_shot"] not in told
    assert LOOK_CARD["buyers"] not in told and LOOK_CARD["buy_reasons"] not in told


def test_the_owners_own_typed_idea_is_confirmed_as_before(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond(
        "produce",
        turn(
            calls=[
                ("take_owners_idea", {"idea": OWNER_IDEA, "idea_number": None, "option_named": ""})
            ]
        ),
        turn(says="On it."),
    )

    answered = _answer(api, session_id, card_id, choices={"length": 2}, idea="On the train.")

    assert answered.status_code == 201, answered.json()
    assert ("agent", "I'll make “Morning commute”, about 30 seconds.") in chat(api, session_id)


def test_a_card_saved_before_shows_and_confirms_as_it_did_though_it_has_shots_and_a_feeling(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    saved = PlanCard.objects.get(session_id=session_id)
    saved.card.pop("whole_ad")
    saved.save(update_fields=["card"])

    [ideas, *_] = _the_card(api, session_id)["questions"]
    assert all("feeling" not in idea and "shots" not in idea for idea in ideas["choices"])
    assert ideas["choices"][0]["opens"] == IDEAS[0]["opens"]

    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, saved.pk, ideas=[0]).status_code == 201

    [message] = [text for role, text in chat(api, session_id) if "I'll make" in text]
    assert "\n" not in message and IDEAS[0]["opens"] not in message
    told = str(given_to_the_producer(3))
    assert f"Opens: {IDEAS[0]['opens']}" in told and "The whole ad" not in told
    assert f"1. {IDEAS[0]['shots'][0]['shows']}" not in told
