"""An exhausted safety block on required work stops spending and gives one kind reply.

Spec #628 / ticket #631: through the chat, with outside services faked at the gateway.
"""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Turn
from jobs.models import Job

from .conftest import READABLE, HeldSteps, chat, recorded, results_of

pytestmark = [pytest.mark.django_db(transaction=True)]

KIND_MESSAGE = (
    "The AI service's safety filter wrongly flagged this product, so I can't make this ad. "
    "It isn't your fault. Please try another product."
)


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_blocked_plan_stops_before_another_tool_or_turn_and_a_message_wakes_it(
    fake_model: FakeModel,
    page_read: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    sentry_events: list[dict[str, Any]],
    settings: Settings,
) -> None:
    settings.PRODUCER_FILTER_RETRY_SECONDS = [0, 0]
    fake_model.respond("produce", turn(calls=[("plan_ad", {}), ("read_ad", {"scene": None})]))

    def blocked(_: object) -> dict[str, Any]:
        raise BlockedBySafetyFilter("content_policy_violation")

    fake_model.answer_unscripted("plan_ad", blocked)
    calls_before = ModelCall.objects.count()
    say("Plan it")

    assert chat(api, session_id)[-1] == ("notice", KIND_MESSAGE)
    # One producer turn, then planning with and without its library sheet. No retry of
    # the producer and the next tool is refused from the same turn once the required step failed.
    assert ModelCall.objects.count() == calls_before + 3
    session = Session.objects.get(pk=session_id)
    read = session.tool_calls.get(tool="read_ad")
    assert read.answer == "cant"
    assert read.result.startswith("Refused:")
    assert read.finished_at is not None
    assert not session.tool_calls.filter(finished_at__isnull=True).exists()
    assert not session.producer_running
    assert not session.system_notes.filter(kind="nudge").exists()
    assert len([text for role, text in chat(api, session_id) if text == KIND_MESSAGE]) == 1
    recorded_stop = [text for _, text in recorded(api, session_id) if "plan_ad" in text]
    assert any("content_policy_violation" in text for text in recorded_stop)
    assert "ad_blocked_by_filter" in {
        warning["kind"] for warning in api.get(f"/api/sessions/{session_id}/warnings/").json()
    }
    assert any(
        event["tags"]["kind"] == "producer_gave_up"
        and "plan_ad" in event["extra"]["text"]
        and "content_policy_violation" in event["extra"]["text"]
        for event in sentry_events
    )

    fake_model.respond("produce", turn("Send the link for the next product."))
    say("Let's try another product")
    assert chat(api, session_id)[-1] == ("agent", "Send the link for the next product.")


def test_a_blocked_fact_check_is_reported_and_pending_scene_work_can_start(
    fake_model: FakeModel,
    planned: None,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    steps: HeldSteps,
) -> None:
    def blocked(_: object) -> dict[str, Any]:
        raise BlockedBySafetyFilter("content_policy_violation")

    fake_model.answer_unscripted("fact_check", blocked)
    reply = "I’ll carry on with the scene."
    fake_model.respond(
        "produce",
        turn(calls=[("create_person", {})]),
        turn(
            calls=[
                ("run_planning_checks", {}),
                (
                    "start_scene_agent",
                    {"scene": 2, "instruction": "Film it.", "quotes": ["Check the plan"]},
                ),
            ]
        ),
        turn(reply),
    )
    say("Check the plan")

    assert chat(api, session_id)[-1] == ("agent", reply)
    assert results_of("run_planning_checks")[0].startswith("Failed: ")
    assert results_of("start_scene_agent")[0].startswith("Started scene 2's agent")
    assert len(steps.held) == 1
    assert not Job.objects.get(session_id=session_id).scenes.filter(fact_checked=True).exists()
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    assert all(warning["kind"] != "ad_blocked_by_filter" for warning in warnings)
    assert any(
        warning["kind"] == "tool_failed"
        and "run_planning_checks" in warning["text"]
        and "content_policy_violation" in warning["text"]
        for warning in warnings
    )
    assert not any(text == KIND_MESSAGE for _, text in chat(api, session_id))


@pytest.mark.parametrize("purpose", ["check_page", "copy_page_text"])
@pytest.mark.parametrize("ads", [1, 2])
def test_a_blocked_page_read_stops_and_names_the_failed_step(
    purpose: str,
    ads: int,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    if ads > 1:
        for _ in range(ads):
            Job.start(session, product_url=product_page_url)
    if purpose != "check_page":
        fake_model.respond("check_page", READABLE)

    def blocked(_: object) -> dict[str, Any]:
        raise BlockedBySafetyFilter("sexual: medium")

    fake_model.answer_unscripted(purpose, blocked)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                ("read_page", {"link": product_page_url, "target_seconds": None}),
                ("cost_so_far", {"ad": 1}),
            ]
        ),
    )
    say(product_page_url)

    assert chat(api, session_id) == [("user", product_page_url), ("notice", KIND_MESSAGE)]
    assert ModelCall.objects.filter(purpose="produce").count() == 1
    cost = session.tool_calls.get(tool="cost_so_far")
    assert cost.answer == "cant" and cost.job_id is None
    assert any(
        "read_page" in text and "sexual: medium" in text for _, text in recorded(api, session_id)
    )


def test_a_producer_turn_exhausts_its_existing_retries_then_uses_the_same_kind_message(
    fake_model: FakeModel,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    settings: Settings,
    sentry_events: list[dict[str, Any]],
) -> None:
    settings.PRODUCER_FILTER_RETRY_SECONDS = [0, 0]
    fake_model.respond("produce", *[BlockedBySafetyFilter("content_filter")] * 3)
    say("Make an ad")

    assert chat(api, session_id) == [("user", "Make an ad"), ("notice", KIND_MESSAGE)]
    assert ModelCall.objects.filter(purpose="produce").count() == 3
    assert any(
        event["tags"]["kind"] == "producer_gave_up" and "content_filter" in event["extra"]["text"]
        for event in sentry_events
    )

    fake_model.respond("produce", turn("What's the link for the other product?"))
    say("Try another product")
    assert chat(api, session_id)[-1] == ("agent", "What's the link for the other product?")


def test_an_optional_picture_block_is_still_given_to_the_producer_to_decide(
    fake_model: FakeModel,
    page_read: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond("draw_person", BlockedBySafetyFilter("content_policy_violation"))
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": "A mug", "references": [], "label": "A mug"})]),
        turn("I'll carry on with the product photos."),
    )
    say("Make a picture")

    assert chat(api, session_id)[-1] == ("agent", "I'll carry on with the product photos.")
    assert not [text for role, text in chat(api, session_id) if text == KIND_MESSAGE]
    assert any(
        "make_picture" in text and "content_policy_violation" in text
        for _, text in recorded(api, session_id)
    )


def test_a_scene_finishing_after_the_filter_stop_cannot_wake_the_producer(
    fake_model: FakeModel,
    checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "start_scene_agent",
                    {"scene": 2, "instruction": "Show its use.", "quotes": ["Go on"]},
                )
            ]
        ),
        turn("On it."),
    )
    say("Go on")
    assert len(steps.held) == 1

    settings.PRODUCER_FILTER_RETRY_SECONDS = [0, 0]

    def blocked(_: object) -> Turn:
        raise BlockedBySafetyFilter("content_policy_violation")

    fake_model.answer_unscripted("produce", blocked)
    say("Change the first line")
    assert chat(api, session_id)[-1] == ("notice", KIND_MESSAGE)
    turns_before = ModelCall.objects.filter(purpose="produce").count()
    # Work already in flight can finish, but its result must not restart the stopped
    # producer and spend anything on another turn.
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": "Need another view."})]))
    steps.run_held()
    assert ModelCall.objects.filter(purpose="produce").count() == turns_before

    fake_model.respond("produce", turn("Send the next product's link."))
    say("Try another product")
    assert chat(api, session_id)[-1] == ("agent", "Send the next product's link.")
