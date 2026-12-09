"""A Producer request always ends on the app's or the owner's side (ticket #1473): Claude
refuses one whose last message is its own ("must end with a user message")."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.loop import CARRY_ON, SYSTEM_NOTE
from agents.models import SystemNote
from gateway import anthropic_adapter
from gateway.fake import FakeModel, turn
from gateway.types import Happened, Said, StepFinished
from jobs.models import Job

from .conftest import ScriptedProducer
from .test_plan_card import _answer, _card_shown, _the_card

pytestmark = pytest.mark.django_db(transaction=True)


def _sent(conversation: list[Happened]) -> list[dict[str, Any]]:
    messages, _ = anthropic_adapter._messages(
        conversation, {picture.key: "" for item in conversation for picture in item.pictures}
    )
    # Where the cache mark sits moves with the end; the words do not.
    for message in messages:
        for block in message["content"]:
            block.pop("cache_control", None)
    return messages


def _carry_on_notes() -> list[SystemNote]:
    return list(SystemNote.objects.filter(kind=SystemNote.Kind.CARRY_ON))


def test_tapping_picks_for_three_ads_ends_the_next_request_on_the_apps_note(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url)
    assert _carry_on_notes() == []
    card_id = _the_card(api, session_id)["id"]
    fake_model.respond("produce", turn(says="On it."))

    answered = _answer(api, session_id, card_id, ideas=[0, 1, 2])

    assert answered.status_code == 201, answered.json()
    assert Job.objects.filter(session_id=session_id).count() == 3
    first = fake_model.turns_taken[-1].handoff.conversation
    # The app's "Ad N: I'll make…" lines come last of what happened, then the app's note.
    lines = [each for each in first if isinstance(each, Said) and each.by == "agent"][-3:]
    assert [line.text.split(":")[0] for line in lines] == ["Ad 1", "Ad 2", "Ad 3"]
    [note] = _carry_on_notes()
    assert note.text == CARRY_ON
    last = first[-1]
    assert isinstance(last, StepFinished) and last.source_id == f"note:{note.pk}"
    assert last.text == f"{SYSTEM_NOTE} {CARRY_ON}"
    assert _sent(list(first))[-1]["role"] == "user"

    producer.told("Make the light warmer.", "Will do.")

    second = fake_model.turns_taken[-1].handoff.conversation
    # Saved once, at the same place, word for word: the later request only grows at its end.
    assert list(second[: len(first)]) == list(first)
    assert len(second) > len(first)
    before, after = _sent(list(first)), _sent(list(second))
    assert after[: len(before) - 1] == before[:-1]
    assert after[len(before) - 1]["content"][: len(before[-1]["content"])] == before[-1]["content"]
    assert len(_carry_on_notes()) == 1


def test_a_chat_ending_with_the_owner_gets_no_note(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.told("What do you think of the colour?", "It suits the shop.")

    assert _carry_on_notes() == []
    assert all(
        _sent(list(each.handoff.conversation))[-1]["role"] == "user"
        for each in fake_model.turns_taken
        if each.purpose == "produce"
    )
