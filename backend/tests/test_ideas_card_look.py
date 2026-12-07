"""The Ideas card shows each whole ad in short lines the owner can scan (#1257)."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import turn
from jobs.models import PlanCard

from .conftest import ScriptedProducer, chat, given_to_the_producer
from .test_plan_card import CARD, OWNER_IDEA, _answer, _card_shown, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _idea(title: str, sentence: str, feeling: str, shots: list[str]) -> dict[str, Any]:
    return {
        "kind": "Gift moment",
        "title": title,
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
                "spoken_words": 0,
                "seconds": 5,
            }
            for number, shows in enumerate(shots, start=1)
        ],
        "length_reason": "Three actions at real speed.",
        "who_is_on_screen": "A father and his daughter.",
        "key_moment": "",
        "face_on_screen": "face_shows_feeling",
        "shows_gift_box": False,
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


def test_the_card_shows_each_ideas_sentence_feeling_and_shots_without_their_timing(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)

    [ideas, *_] = _the_card(api, session_id)["questions"]
    for shown, idea in zip(ideas["choices"], IDEAS, strict=True):
        assert shown["opens"] == idea["opens"]
        assert shown["feeling"] == idea["feeling"]
        assert shown["shots"] == [{"shows": shot["shows"]} for shot in idea["shots"]]
        assert "who_is_on_screen" not in shown and "spoken_lines" not in shown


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
