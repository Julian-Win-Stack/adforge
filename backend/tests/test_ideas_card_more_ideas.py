"""The ideas an owner didn't make stay usable after the Ideas card is answered (spec #1634):
the card's view lists the ideas that have an ad, "Make idea N too" starts one more, and
"Change idea N" shows a new card with only the ideas not made yet. The Producer is scripted
and the model faked."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import turn
from jobs.models import Job, PlanCard

from .conftest import ScriptedProducer, chat, results_of
from .test_ideas_card_change import FROST_AT_NIGHT, _cards
from .test_ideas_card_look import IDEAS, LOOK_CARD
from .test_plan_card import _answer, _card_shown, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

VOICE = {"asks": "Use voice-over?", "choices": ["Yes", "No"], "pick": 2, "product_options": None}
CARD = {**LOOK_CARD, "questions": [VOICE]}


def _take(**given: Any) -> tuple[str, dict[str, Any]]:
    return ("take_owners_idea", {"idea": None, "idea_number": None, "option_named": "", **given})


def _first_idea_made(
    producer: ScriptedProducer, link: str, api: APIClient, session_id: str
) -> dict[str, Any]:
    """Show the card and answer it with idea 1 and "Yes" to the voice-over question."""
    _card_shown(producer, link, card=CARD)
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="Making it now."))
    answered = _answer(api, session_id, card["id"], ideas=[0], choices={"question_1": 0})
    assert answered.status_code == 201, answered.json()
    return _the_card(api, session_id)


def test_an_answered_card_lists_the_ideas_that_have_an_ad(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = _first_idea_made(producer, product_page_url, api, session_id)

    assert card["state"] == "answered"
    assert card["made"] == [0]


def test_make_idea_too_starts_that_idea_and_the_card_lists_it_as_made(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _first_idea_made(producer, product_page_url, api, session_id)
    said = f"Make idea 2 too: {IDEAS[1]['title']}"

    producer.told(said, _take(idea_numbers=[2]), "Starting it.")

    ads = Job.objects.filter(session_id=session_id).order_by("number")
    assert [(ad.chosen_plan or {})["idea"]["title"] for ad in ads] == [
        IDEAS[0]["title"],
        IDEAS[1]["title"],
    ]
    assert ("user", said) in chat(api, session_id)
    card = _the_card(api, session_id)
    assert card["state"] == "answered"
    assert card["made"] == [0, 1]
    # The owner's own answer still reads as it did.
    assert card["answer"]["plan"] == [0]


def test_an_open_card_answered_by_a_take_lists_the_ideas_it_started(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=CARD)

    producer.told("make the third one", _take(idea_numbers=[3]), "Starting it.")

    assert _the_card(api, session_id)["made"] == [2]


def test_change_idea_after_the_answer_shows_a_card_of_the_ideas_not_made_and_makes_nothing(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _first_idea_made(producer, product_page_url, api, session_id)
    before = list(Job.objects.filter(session_id=session_id).values_list("pk", "chosen_plan"))
    said = f"Change idea 2 ({IDEAS[1]['title']}): make it at night."
    rewrite_idea = {
        **FROST_AT_NIGHT,
        "shots": [
            {**FROST_AT_NIGHT["shots"][0], "starts_from_photo": "999"},
            *FROST_AT_NIGHT["shots"][1:],
        ],
    }
    rewrite = turn(
        calls=[
            (
                "change_ideas",
                {
                    "ideas": [{**rewrite_idea, "replaces": 2}],
                    "ideas_pick": None,
                    "pick_why": "",
                    "why": "The owner asked to change idea 2.",
                },
            )
        ]
    )

    producer.told(said, rewrite)

    old, new = _cards(api, session_id)
    assert old["state"] == "answered" and old["made"] == [0]
    assert new["state"] == "open"
    ideas = new["questions"][0]["choices"]
    assert [idea["title"] for idea in ideas] == ["A walker out at night", IDEAS[2]["title"]]
    assert [idea.get("changed", False) for idea in ideas] == [True, False]
    assert new["ticked"] == [0]
    # The answer the owner gave on the first card is kept, not asked again.
    assert new["answers_kept"] is True
    assert new["chosen"] == {"question_1": 0}
    assert new["answered"] == ["question_1"]
    # The pick had an ad, so the rewritten idea is the pick.
    assert new["questions"][0]["pick"] == 0
    assert list(Job.objects.filter(session_id=session_id).values_list("pk", "chosen_plan")) == (
        before
    )
    told = results_of("change_ideas")[0]
    assert "idea 1 was idea 2" in told and "idea 2 was idea 3" in told
    assert "Idea 1, shot 1: picture 999 is not a real picture of this product." in told
    assert PlanCard.objects.filter(session_id=session_id, answered_at=None).count() == 1


def _rewrite(*ideas: tuple[int, dict[str, Any]], **more: Any) -> Any:
    return turn(
        calls=[
            (
                "change_ideas",
                {
                    "ideas": [{**idea, "replaces": number} for number, idea in ideas],
                    "ideas_pick": None,
                    "pick_why": "",
                    "why": "The owner asked for changes.",
                    **more,
                },
            )
        ]
    )


def test_a_rewrite_of_a_made_idea_alone_is_refused_and_shows_nothing(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _first_idea_made(producer, product_page_url, api, session_id)

    producer.told("change the first idea", _rewrite((1, FROST_AT_NIGHT)), "Sorry.")

    told = results_of("change_ideas")[0]
    assert "idea 1 already has an ad" in told and "ideas 2 and 3" in told
    assert len(_cards(api, session_id)) == 1


def test_a_made_idea_named_beside_one_not_made_is_left_off_and_said(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _first_idea_made(producer, product_page_url, api, session_id)

    producer.told(
        "change ideas 1 and 3",
        _rewrite(
            (1, FROST_AT_NIGHT),
            (3, {**FROST_AT_NIGHT, "title": "Packed at night"}),
            ideas_pick=3,
            pick_why="A night trip shows the warmth.",
        ),
    )

    _, new = _cards(api, session_id)
    ideas = new["questions"][0]["choices"]
    assert [idea["title"] for idea in ideas] == [IDEAS[1]["title"], "Packed at night"]
    assert new["ticked"] == [1]
    # The pick names the idea as the answered card numbers it.
    assert new["questions"][0]["pick"] == 1
    assert new["pick_why"] == "A night trip shows the warmth."
    told = results_of("change_ideas")[0]
    assert "idea 1 already has an ad, so it was left off the new card" in told
