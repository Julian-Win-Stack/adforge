"""The Ideas card's go covers the first plan: the Producer never asks the owner for a second go
before making it (#1181). A replan of an approved ad still waits for a new go."""

from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.go_asks import asks_for_a_go, without_go_asks
from agents.models import REPLAN_GO, SystemNote, ToolCall
from chat.models import Message
from gateway.fake import FakeModel, turn

from .conftest import ScriptedProducer, recorded
from .test_plan_card import _answer, _card_shown, _the_card
from .test_replan import SHOTS, _plan
from .test_write_plan import free_plan_from, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

# The asks the Producer posted in the live app after a first plan (Dec 4 2026).
LIVE_ASKS = [
    "Give me the go to make this ad, or tell me what you'd change.",
    "Give me the go on this shot plan and I'll start production.",
    "Give me the go on this plan and I'll start production.",
    "Give me the go-ahead and I'll make this first version.",
    "Say **go** to start production.",
    "If this shot plan looks right, say **go** and I'll start production.",
]
PLAN_TEXT = "Scene 1: Maya lifts the mug to the window.\nScene 2: The mug on the table, $24."


def _agent_texts(session_id: str) -> list[str]:
    return list(
        Message.objects.filter(session_id=session_id, role=Message.Role.AGENT)
        .exclude(text="")
        .order_by("seq")
        .values_list("text", flat=True)
    )


def _answer_the_card_then_plan(
    producer: ScriptedProducer, api: APIClient, link: str, *replies: Any
) -> None:
    _card_shown(producer, link)
    card = _the_card(api, producer.session_id)
    producer.fake_model.respond(
        "produce",
        turn(calls=[("write_plan", {**free_plan_from(plan()), "why": "Plan from the card."})]),
        *replies,
    )
    answered = _answer(api, producer.session_id, card["id"], choices={"plan": 0})
    assert answered.status_code == 201, answered.json()


@pytest.mark.parametrize("ask", LIVE_ASKS)
def test_a_go_ask_after_the_first_plan_is_removed_and_recorded(
    producer: ScriptedProducer,
    api: APIClient,
    product_page_url: str,
    settings: Settings,
    ask: str,
) -> None:
    settings.PRODUCER_MOST_NUDGES = 1
    _answer_the_card_then_plan(
        producer, api, product_page_url, turn(says=f"{PLAN_TEXT}\n\nCast: Maya. {ask}")
    )

    assert ToolCall.objects.get(tool="write_plan").asked_about != REPLAN_GO
    texts = _agent_texts(producer.session_id)
    assert f"{PLAN_TEXT}\n\nCast: Maya." in texts
    assert not any(asks_for_a_go(text) for text in texts)
    assert recorded(api, producer.session_id, kind="second_go_removed") == [
        ("info", f"Removed a go ask after the first plan: “{ask}”")
    ]
    # Nothing waits on the owner: code nudges the Producer on.
    assert SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()


def test_a_reply_that_is_only_a_go_ask_posts_nothing(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _answer_the_card_then_plan(
        producer, api, product_page_url, turn(says="Say **go** to start production.")
    )

    # Only the card's own acknowledgement is left.
    assert _agent_texts(producer.session_id) == [
        "I'll make “Hot all morning”, about 15 seconds.\nOpens on Hot all morning."
    ]
    assert len(recorded(api, producer.session_id, kind="second_go_removed")) == 1


def test_the_owners_next_message_ends_the_window(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _answer_the_card_then_plan(producer, api, product_page_url, turn(says=PLAN_TEXT))

    producer.told("Can it be shorter?", "Should I make it shorter? Say go and I'll replan.")

    assert "Should I make it shorter? Say go and I'll replan." in _agent_texts(producer.session_id)
    assert not recorded(api, producer.session_id, kind="second_go_removed")


def test_a_replan_still_asks_for_and_waits_for_the_owners_go(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    product_page_url: str,
    settings: Settings,
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, _plan(scenes=SHOTS[:2]), target_seconds=14
    )
    settings.PRODUCER_MOST_NUDGES = 2
    ask = "Give me the go on this plan and I'll start production."

    producer.told(
        "Please shorten it. Let me see the plan before you make it.",
        ("write_plan", _plan(scenes=[{**SHOTS[0], "same_as": 1}], target_seconds=8)),
        f"The shorter plan is one scene. {ask}",
    )

    assert ToolCall.objects.filter(tool="write_plan").last().asked_about == REPLAN_GO  # type: ignore[union-attr]
    assert f"The shorter plan is one scene. {ask}" in _agent_texts(producer.session_id)
    assert not recorded(api, producer.session_id, kind="second_go_removed")
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()


def test_a_go_ask_in_the_turn_that_writes_the_first_plan_is_removed(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url)
    card = _the_card(api, producer.session_id)
    producer.fake_model.respond(
        "produce",
        turn(
            says=f"{PLAN_TEXT} Say **go** to start production.",
            calls=[("write_plan", {**free_plan_from(plan()), "why": "Plan from the card."})],
        ),
        turn(says="Starting now."),
    )

    assert _answer(api, producer.session_id, card["id"], choices={"plan": 0}).status_code == 201

    assert PLAN_TEXT in _agent_texts(producer.session_id)
    assert len(recorded(api, producer.session_id, kind="second_go_removed")) == 1


def test_the_producers_own_rewrite_of_its_first_plan_needs_no_go(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    rewrite = {**free_plan_from(plan()), "why": "A check asked for a shorter scene."}
    _answer_the_card_then_plan(
        producer,
        api,
        product_page_url,
        turn(calls=[("write_plan", rewrite)]),
        turn(says=f"{PLAN_TEXT} Give me the go on this plan and I'll start production."),
    )

    assert [call.asked_about for call in ToolCall.objects.filter(tool="write_plan")] == ["", ""]
    assert PLAN_TEXT in _agent_texts(producer.session_id)
    assert len(recorded(api, producer.session_id, kind="second_go_removed")) == 1


@pytest.mark.parametrize("ask", LIVE_ASKS)
def test_each_live_ask_is_a_go_ask(ask: str) -> None:
    assert asks_for_a_go(ask)


@pytest.mark.parametrize(
    "sentence",
    [
        "Say goodbye to tangles.",
        "Perfect for on the go.",
        "It is the go-to gift.",
        "Would you like black or navy?",
        "Tell me if you want to go with black.",
        "Send snacks on the go.",
        "Tell me to go with black or navy.",
        "Send me the voice file, or tell me to go ahead without it.",
        'Voiceover: "Long day? Give it a go."',
        "Give it a go today!",
    ],
)
def test_other_sentences_are_not_go_asks(sentence: str) -> None:
    assert not asks_for_a_go(sentence)


def test_a_price_is_never_cut_at_its_decimal_point() -> None:
    kept, removed = without_go_asks("It costs $24.99 today. Say go and I'll start.")

    assert kept == "It costs $24.99 today."
    assert removed == ["Say go and I'll start."]


def test_only_the_asking_sentence_and_its_empty_line_are_removed() -> None:
    text = "Here is the plan.\n\nSay **go** to start production.\n\nMusic: soft guitar. Say go!"

    kept, removed = without_go_asks(text)

    assert kept == "Here is the plan.\n\nMusic: soft guitar."
    assert removed == ["Say **go** to start production.", "Say go!"]
