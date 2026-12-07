"""The producer carries on by itself (spec #272, Part 2): the shop owner never has to type
"please carry on" to get an unfinished ad moving. Through the chat, the producer's model
faked: a turn that ends with the ad unfinished and nothing waiting is nudged (2a), and a turn
the safety filter stopped is taken again (2b). Neither shows in the owner's chat; each is
recorded and sent to Sentry."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from agents import page_for_producer
from agents.loop import SYSTEM_NOTE
from agents.models import SystemNote, ToolCall
from agents.tasks import FILTER_KEPT_STOPPING, FILTER_RETRY_NOTE
from chat.models import Message, Session
from gateway.fake import turn
from gateway.types import BlockedBySafetyFilter, Image, Turn
from jobs import notices
from jobs.models import Job, Scene, SceneStep
from jobs.notices import post_notice, warnings_for_ad

from .conftest import READABLE, ScriptedProducer, chat, checked_plan, given_to_the_producer
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

REFUSED = BlockedBySafetyFilter("content_policy_violation")


@pytest.fixture(autouse=True)
def _carries_on(settings: Settings) -> None:
    """The producer carries on by itself, as it does outside tests, with no time waited."""
    settings.PRODUCER_MOST_NUDGES = 2
    settings.PRODUCER_FILTER_RETRY_SECONDS = [0, 0]


@pytest.fixture
def no_nudges(settings: Settings) -> None:
    """Only the filter's retries: a test of them, asked before the page is read, scripts no
    turn for a nudge."""
    settings.PRODUCER_MOST_NUDGES = 0


@pytest.fixture
def no_photos_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    """The producer is shown no product photo with the page, so these tests see the filter's
    retries of its turn: with photos in its conversation, a refused turn is first taken again
    without them (tests/test_producer_sees_the_page.py)."""
    page_view = page_for_producer.page_view

    def without_pictures(job: Job, *, from_library_number: int = 1) -> tuple[str, list[Image]]:
        words, _ = page_view(job, from_library_number=from_library_number)
        return words, []

    monkeypatch.setattr(page_for_producer, "page_view", without_pictures)


def _planned(producer: ScriptedProducer, product_page_url: str, *after: Any) -> None:
    """The page read and the ad planned in one message, the producer then going to stop with
    every scene unmade, and taking `after`."""
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None, "why": "To start."}),
        ("write_plan", free_plan_from(checked_plan())),
        *after,
    )


def _nudges(session_id: str) -> list[str]:
    return list(
        SystemNote.objects.filter(session_id=session_id, kind=SystemNote.Kind.NUDGE).values_list(
            "text", flat=True
        )
    )


def _kinds(*names: str) -> list[str]:
    job = Job.objects.get()
    return [warning["kind"] for warning in warnings_for_ad(job) if warning.get("kind") in names]


def test_a_producer_that_stops_with_the_ad_unfinished_is_nudged_and_carries_on(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    sentry_events: list[dict[str, Any]],
) -> None:
    _planned(
        producer,
        product_page_url,
        "Here's the plan.",
        # Nudged, it carries on with a tool.
        ("read_ad", {"scene": None, "why": "Nudged to carry on."}),
        "Carrying on with the ad.",
        # Nudged again, it tells the shop owner why it can't: that answers the nudge.
        "The remaining scenes couldn't be made from this plan.",
    )

    [first, second] = _nudges(session_id)
    assert "scenes 1, 2 and 3 aren't made yet" in first
    assert "Carry on" in first
    assert second == first
    # The nudge is given to the producer as a note from the system, never shown to the owner.
    assert f"{SYSTEM_NOTE} {first}" in str(given_to_the_producer(4))
    shown = chat(api, session_id)
    assert all(first not in text for _, text in shown)
    assert shown[-1] == (
        "agent",
        "The remaining scenes couldn't be made from this plan.",
    )
    assert _kinds("producer_nudged") == ["producer_nudged", "producer_nudged"]
    assert [event["fingerprint"] for event in sentry_events].count(
        ["notice", "producer_nudged"]
    ) == 2


def test_a_nudge_answered_with_words_alone_is_not_followed_by_another(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    _planned(
        producer,
        product_page_url,
        "Here's the plan.",
        "The remaining scenes couldn't be made from this plan.",
    )

    assert len(_nudges(session_id)) == 1


def test_withdrawing_an_interrupt_during_a_real_turn_does_not_suppress_its_nudge(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    def withdraw_interrupt() -> Turn:
        url = f"/api/sessions/{session_id}/messages/"
        posted = api.post(url, {"text": "An interrupt I want to withdraw."}, format="json")
        assert posted.status_code == 201
        seq = posted.json()["message"]["seq"]
        assert api.delete(f"{url}{seq}/").status_code == 204
        return turn(says="Here's the plan.")

    _planned(
        producer,
        product_page_url,
        withdraw_interrupt,
        "The remaining scenes need another reference.",
    )

    assert len(_nudges(session_id)) == 1
    assert chat(api, session_id)[-1] == ("agent", "The remaining scenes need another reference.")


def test_after_two_nudges_with_no_end_the_owner_is_told_plainly_that_it_stopped(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    producer.expect_stop()
    _planned(
        producer,
        product_page_url,
        turn(says="Here's the plan."),
        turn(calls=[("read_ad", {"scene": None, "why": "Nudged."})]),
        turn(),
        turn(calls=[("read_ad", {"scene": None, "why": "Nudged again."})]),
        turn(),
    )

    assert len(_nudges(session_id)) == 2
    assert chat(api, session_id)[-1] == (
        "notice",
        "I stopped before scenes 1, 2 and 3 were made. Send me any message and I'll pick it up.",
    )
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert messages[-1]["level"] == "problem"


def test_no_nudge_while_a_scene_step_is_running(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    def a_step_still_running() -> Turn:
        # Started by a tool earlier in the work: its result will wake the producer.
        scene = Scene.objects.get(number=1)
        SceneStep.objects.create(
            scene=scene,
            kind=SceneStep.Kind.FILM_SCENE,
            tool_call=ToolCall.objects.get(tool="write_plan"),
            line=scene.line,
        )
        return turn(says="Scene 1's clip is on its way.")

    _planned(producer, product_page_url, a_step_still_running)

    assert _nudges(session_id) == []


@pytest.mark.parametrize(
    "kind", [kind for kind in notices.KINDS if kind.asks], ids=lambda kind: kind.name
)
def test_no_nudge_while_code_asked_the_shop_owner_something_the_ad_waits_on(
    kind: notices.Kind, producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    def code_asks() -> Turn:
        # Only a page or product photo missing before the ad starts asks the owner.
        post_notice(Job.objects.get(), kind, "Could you send another photo?", Message.Level.INFO)
        return turn(says="Here's the plan.")

    _planned(producer, product_page_url, code_asks)

    assert _nudges(session_id) == []


def test_no_nudge_once_the_run_is_held_by_the_step_limit(
    producer: ScriptedProducer, product_page_url: str, session_id: str, settings: Settings
) -> None:
    settings.MAX_TOOL_CALLS_PER_MESSAGE = 2

    _planned(producer, product_page_url, ("read_ad", {"scene": None, "why": "One past the limit."}))

    assert _nudges(session_id) == []


def test_no_nudge_while_the_page_panel_waits_for_the_shop_owners_page(
    producer: ScriptedProducer, httpserver: HTTPServer, session_id: str
) -> None:
    httpserver.expect_request("/products/gone").respond_with_data("Not here", status=404)
    gone = httpserver.url_for("/products/gone")

    producer.told(
        f"Make an ad for {gone}",
        ("read_page", {"link": gone, "target_seconds": None, "why": "To start."}),
        "I'll make the ad once I have the page.",
    )

    assert _nudges(session_id) == []


def test_no_nudge_while_the_shop_owner_paused(
    producer: ScriptedProducer, product_page_url: str, session_id: str
) -> None:
    def paused_as_it_replies() -> Turn:
        # Pressed as the model answered: the producer's next look finds the run paused.
        Session.objects.filter(pk=session_id).update(paused_at=datetime.now(UTC))
        return turn(says="Here's the plan.")

    _planned(producer, product_page_url, paused_as_it_replies)

    assert _nudges(session_id) == []


def test_a_turn_the_filter_stopped_is_taken_again_and_the_ad_carries_on_unseen(
    no_nudges: None,
    no_photos_shown: None,
    producer: ScriptedProducer,
    page_read: str,
    api: APIClient,
    session_id: str,
    sentry_events: list[dict[str, Any]],
) -> None:
    before = chat(api, session_id)

    producer.told("Tell me where we are", REFUSED, "The plan is ready.")

    assert chat(api, session_id) == [
        *before,
        ("user", "Tell me where we are"),
        ("agent", "The plan is ready."),
    ]
    assert _kinds("producer_retried") == ["producer_retried"]
    assert ["notice", "producer_retried"] in [event["fingerprint"] for event in sentry_events]
    # Retried once with the same conversation: no note yet.
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.FILTER_RETRY).exists()


def test_the_second_retry_adds_a_note_to_carry_on(
    no_nudges: None,
    no_photos_shown: None,
    producer: ScriptedProducer,
    page_read: str,
) -> None:
    producer.told("Carry on", REFUSED, REFUSED, "Carrying on.")

    assert f"{SYSTEM_NOTE} {FILTER_RETRY_NOTE}" in str(given_to_the_producer(5))
    assert _kinds("producer_retried") == ["producer_retried", "producer_retried"]


def test_after_two_retries_the_owner_is_told_plainly_never_to_start_a_new_session(
    no_nudges: None,
    no_photos_shown: None,
    producer: ScriptedProducer,
    page_read: str,
    api: APIClient,
    session_id: str,
) -> None:
    producer.expect_stop()

    producer.told("Carry on", REFUSED, REFUSED, REFUSED)

    shown = chat(api, session_id)
    assert shown[-1] == ("notice", FILTER_KEPT_STOPPING)
    assert not any("new session" in text for _, text in shown)
    assert _kinds("producer_gave_up") == ["producer_gave_up"]


def test_each_stop_of_the_filter_gets_its_own_retries(
    no_nudges: None,
    no_photos_shown: None,
    producer: ScriptedProducer,
    page_read: str,
) -> None:
    # Refused, taken again and carried on; later refused twice more, and still carried on.
    producer.told(
        "Carry on",
        REFUSED,
        turn(calls=[("read_ad", {"scene": None, "why": "To check the plan."})]),
        REFUSED,
        REFUSED,
        "The plan is ready.",
    )

    assert _kinds("producer_retried") == ["producer_retried"] * 3
