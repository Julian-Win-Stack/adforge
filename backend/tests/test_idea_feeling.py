"""The one-agent Ideas card carries people and feeling into the chosen plan."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import turn
from jobs.models import Job, PlanCard

from .conftest import ScriptedProducer, given_to_the_producer, handoffs, results_of, shots_for
from .test_plan_card import CARD, _answer, _card_shown, _messages, _the_card
from .test_plan_idea_and_purpose import a_plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PEOPLE = "A friend opens a gift while the giver watches, with no spoken lines."
FEELING = "It feels good when someone remembers a little thing about you."


def _directions() -> list[dict[str, Any]]:
    return [
        {
            "kind": kind,
            "shots": shots_for(15),
            "title": title,
            "built_on": reason,
            "opens": opens,
            "why": "It gives the buyer a way to imagine the product in use.",
            "length_reason": "The idea shows one change.",
            "who_is_on_screen": people,
            "face_on_screen": "no_one" if people.startswith("No one") else "face_shows_feeling",
            "spoken_lines": lines,
            "feeling": feeling,
        }
        for kind, title, reason, opens, people, lines, feeling in (
            (
                "Gifting",
                "Thought of you",
                "A personal gift",
                "One friend makes room at the table.",
                PEOPLE,
                0,
                FEELING,
            ),
            (
                "Product detail",
                "The finishing touch",
                "The distinctive finish",
                "Light finds the edge.",
                "No one. No spoken lines.",
                0,
                "Curiosity",
            ),
            (
                "Day in the life",
                "Getting ready",
                "Easy to use daily",
                "Two people are getting ready.",
                "One person helps another put it on and says one short line.",
                1,
                "Getting ready together feels like an easy part of the day.",
            ),
        )
    ]


@pytest.mark.parametrize(
    ("missing", "box_name"), [("who_is_on_screen", "who is on screen"), ("feeling", "feeling")]
)
def test_an_idea_missing_a_box_keeps_the_card_out_of_chat(
    missing: str,
    box_name: str,
    api: APIClient,
    session_id: str,
    producer: ScriptedProducer,
    product_page_url: str,
) -> None:
    ideas = _directions()
    del ideas[1][missing]
    producer.fake_model.answer_unscripted("produce", lambda _: turn())

    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})

    [refused] = results_of("show_plan_card")
    assert refused.startswith("Refused:")
    assert ideas[1]["title"] in refused and box_name in refused
    assert not any(message["plan_card"] for message in _messages(api, session_id))
    assert not PlanCard.objects.filter(session_id=session_id).exists()


def test_the_private_idea_details_follow_the_owners_pick_into_the_saved_plan(
    api: APIClient, session_id: str, producer: ScriptedProducer, product_page_url: str
) -> None:
    ideas = _directions()
    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})

    card = _the_card(api, session_id)
    assert card["questions"][0]["choices"] == [
        {
            **{
                key: value
                for key, value in idea.items()
                if key not in {"who_is_on_screen", "face_on_screen", "spoken_lines", "feeling"}
            },
            "different_from_video": "",
            "seconds": 15,
        }
        for idea in ideas
    ]
    saved = PlanCard.objects.get(session_id=session_id).card["questions"][0]["choices"]
    assert saved == [{**idea, "seconds": 15} for idea in ideas]

    sentence = "A friend opens a remembered gift without speaking and feels known by its giver."
    plan = {**a_plan(), "idea": sentence, "key_moment_face": "presenter"}
    producer.fake_model.respond("produce", turn(calls=[("write_plan", plan)]), turn(says="Ready."))

    answer = _answer(api, session_id, card["id"], choices={"plan": 0})

    assert answer.status_code == 201, answer.json()
    job = Job.objects.get(session_id=session_id)
    assert job.chosen_plan and job.chosen_plan["idea"] == {**ideas[0], "seconds": 15}
    assert job.idea == sentence and job.scenes.count() == 3
    assert sentence in handoffs("produce")[-1]["snapshot"]
    accepted = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert PEOPLE in accepted and FEELING in accepted
    assert ideas[1]["feeling"] not in accepted


def test_a_saved_card_without_the_new_details_still_accepts_a_pick(
    api: APIClient, session_id: str, producer: ScriptedProducer, product_page_url: str
) -> None:
    plain_ideas = [
        {
            **{
                key: value
                for key, value in idea.items()
                if key not in {"who_is_on_screen", "spoken_lines", "feeling", "length_reason"}
            },
            "seconds": 15,
        }
        for idea in _directions()
    ]
    _card_shown(producer, product_page_url, card={**CARD, "ideas": _directions()})
    saved = PlanCard.objects.get(session_id=session_id)
    saved.card["questions"][0]["choices"] = plain_ideas
    saved.card["questions"] = saved.card["questions"][:1]
    saved.save(update_fields=["card"])
    card = _the_card(api, session_id)
    assert [question["key"] for question in card["questions"]] == ["plan"]

    producer.fake_model.respond("produce", turn(says="I have the choice."))
    answer = _answer(api, session_id, card["id"], choices={"plan": 1})

    assert answer.status_code == 201, answer.json()
    job = Job.objects.get(session_id=session_id)
    assert job.chosen_plan and job.chosen_plan["idea"] == plain_ideas[1]
    accepted = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert plain_ideas[1]["title"] in accepted
