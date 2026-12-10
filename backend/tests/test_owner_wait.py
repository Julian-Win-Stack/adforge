"""The chat says what the shop owner waits for (spec #1475): while the first Ideas card is on
its way after a product link, the poll's X-Owner-Wait header is {"for": "ideas"}, so the page
can say the three ideas arrive in about 2 minutes. Through the chat from the first message,
outside services faked."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from chat.api import OWNER_WAIT_HEADER
from gateway.fake import FakeModel, turn
from gateway.types import ModelRequest, Turn
from jobs.models import Job, PlanCard

from .conftest import READABLE, signed_in_client
from .test_plan_card import CARD, OWNER_IDEA, _answer

pytestmark = pytest.mark.django_db(transaction=True)

IDEAS = {"for": "ideas"}
FIRST_REPLY = "This is an insulated mug. Three ideas are on the way."


def owner_wait(session_id: str) -> dict[str, Any] | None:
    """The poll's X-Owner-Wait, read as the page reads it; None when absent."""
    polled = signed_in_client().get(f"/api/sessions/{session_id}/messages/")
    assert polled.status_code == 200
    value = polled.headers.get(OWNER_WAIT_HEADER)
    return None if value is None else json.loads(value)


def test_the_ideas_wait_lasts_from_the_product_link_until_the_first_ideas_card(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    seen: list[dict[str, Any] | None] = []

    def reading(_: ModelRequest[Any]) -> dict[str, str]:
        seen.append(owner_wait(session_id))
        return READABLE

    def card_turn() -> Turn:
        seen.append(owner_wait(session_id))
        return turn(calls=[("show_plan_card", CARD)])

    fake_model.answer_unscripted("check_page", reading)
    fake_model.respond("write_first_reply", {"text": FIRST_REPLY})
    fake_model.respond("produce", card_turn)

    say(f"Make an ad for {product_page_url}")

    # While the page is read, and while the agent writes the card.
    assert seen == [IDEAS, IDEAS]
    assert owner_wait(session_id) is None

    # The owner's notes bring a new card: the wait never comes back.
    def new_card() -> Turn:
        seen.append(owner_wait(session_id))
        return turn(calls=[("show_plan_card", CARD)])

    fake_model.respond("produce", new_card, turn(says="Here are new ideas."))
    say("Make them all happier")
    assert PlanCard.objects.filter(session_id=session_id).count() == 2
    assert seen[-1] is None
    assert owner_wait(session_id) is None

    # Nor after the pick.
    fake_model.respond("produce", turn(says="I'll plan it."))
    newest = PlanCard.objects.filter(session_id=session_id, replaced_at=None).get()
    picked = _answer(api, session_id, newest.pk, ideas=[0])
    assert picked.status_code == 201, picked.json()
    # The wait is now for the picked ads (tests/test_ads_wait.py), never for ideas.
    assert (owner_wait(session_id) or {}).get("for") == "ads"


def test_a_first_message_without_a_product_link_has_no_wait(
    fake_model: FakeModel, say: Callable[..., None], session_id: str
) -> None:
    seen: list[dict[str, Any] | None] = []

    def answer() -> Turn:
        seen.append(owner_wait(session_id))
        return turn(says="Hi! Send me a link to your product page.")

    fake_model.respond("produce", answer)

    say("Hello")

    assert seen == [None]
    assert owner_wait(session_id) is None


def test_an_ad_started_in_the_owners_own_words_ends_the_wait_without_a_card(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], session_id: str
) -> None:
    seen: list[dict[str, Any] | None] = []

    def own_idea() -> Turn:
        seen.append(owner_wait(session_id))
        return turn(
            calls=[
                ("take_owners_idea", {"idea": OWNER_IDEA, "idea_number": None, "option_named": ""})
            ]
        )

    fake_model.answer_unscripted("check_page", lambda _: READABLE)
    fake_model.respond("write_first_reply", {"text": FIRST_REPLY})
    fake_model.respond("produce", own_idea, turn(says="I'll make your idea."))

    say(f"Make an ad of someone drinking from it on the morning train {product_page_url}")

    # Before the agent takes the owner's idea, the chat still waits for ideas.
    assert seen == [IDEAS]
    assert not PlanCard.objects.filter(session_id=session_id).exists()
    job = Job.objects.get(session_id=session_id)
    assert job.chosen_plan is not None and job.chosen_plan["idea"] is not None
    assert (owner_wait(session_id) or {}).get("for") == "ads"
