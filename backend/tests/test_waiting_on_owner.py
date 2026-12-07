"""The chat says when it waits on the shop owner (spec #1377): the poll's X-Waiting-On-Owner
header and the chat list's `waiting`. Code works it out from what runs and what is left, so the
page shows "Waiting for your answer" whatever the agent wrote. Through the chat, outside
services faked."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from chat.api import WAITING_ON_OWNER_HEADER
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from gateway.types import Turn
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import HeldSteps, ScriptedProducer
from .test_carries_on import _planned
from .test_pause import pause, resume, scene_call, step_of, three_scenes_started
from .test_plan_card import _answer, _card_shown, _the_card

pytestmark = [pytest.mark.django_db(transaction=True)]

__all__ = ["three_scenes_started"]


def header(api: APIClient, session_id: str) -> bool:
    polled = api.get(f"/api/sessions/{session_id}/messages/")
    assert polled.status_code == 200
    value = polled[WAITING_ON_OWNER_HEADER]
    assert value in ("true", "false")
    return value == "true"


def listed(api: APIClient, session_id: str) -> bool:
    [row] = [row for row in api.get("/api/sessions/").json() if row["id"] == session_id]
    waiting: bool = row["waiting"]
    return waiting


def waits(api: APIClient, session_id: str) -> bool:
    """The poll's header and the list's mark, which must agree for a recent chat."""
    polled = header(api, session_id)
    assert listed(api, session_id) == polled
    return polled


def finish_every_ad(session_id: str) -> None:
    for job in Job.objects.filter(session_id=session_id):
        ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.FINISHED_AD)


def test_on_hold_after_a_pause_the_chat_waits_until_the_agent_resumes_and_a_step_runs(
    api: APIClient,
    fake_model: FakeModel,
    three_scenes_started: None,
    steps: HeldSteps,
    session_id: str,
    say: Callable[..., None],
) -> None:
    pause(api, session_id)
    steps.run_held()
    assert not SceneStep.objects.filter(status=SceneStep.Status.RUNNING).exists()

    # Paused, the owner hasn't written: the page says "Paused", not waiting.
    assert not waits(api, session_id)

    # The owner writes; the agent answers and doesn't resume. Its turn ends on hold.
    fake_model.respond("produce", turn(says="Got it. Should I carry on with these scenes?"))
    say("Make the mug blue")
    assert Session.objects.get(pk=session_id).on_hold_since is not None
    assert waits(api, session_id)

    # The agent resumes and a step runs: no longer waiting.
    fake_model.respond(
        "produce",
        turn(calls=[resume("go on"), scene_call(2, "Scene 2 shows the mug in use.")]),
        turn(says="Making scene 2's picture."),
    )
    say("go on")
    assert step_of(2).status == "running"
    assert not waits(api, session_id)


def test_an_open_ideas_card_waits_and_answering_it_starts_a_turn_that_does_not(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    producer_starts_page_read: None,
) -> None:
    _card_shown(producer, product_page_url)
    assert waits(api, session_id)

    seen: list[bool] = []

    def during_the_turn() -> Turn:
        seen.append(header(api, session_id))
        return turn(says="I'll make it.")

    producer.fake_model.respond("produce", during_the_turn)
    card_id = _the_card(api, session_id)["id"]
    assert _answer(api, session_id, card_id, use_picks=True).status_code == 201
    assert seen == [False]


def test_a_chat_whose_every_ad_is_finished_and_nothing_is_asked_does_not_wait(
    api: APIClient, session_id: str, planned: None
) -> None:
    assert waits(api, session_id)
    finish_every_ad(session_id)
    assert not waits(api, session_id)


def test_a_dropped_ad_without_a_video_does_not_make_a_chat_wait(
    api: APIClient, session_id: str, planned: None
) -> None:
    finish_every_ad(session_id)
    first = Job.objects.get(session_id=session_id)
    Job.objects.create(
        session_id=session_id, product=first.product, number=2, dropped_at=timezone.now()
    )
    assert not waits(api, session_id)


def test_a_new_empty_chat_does_not_wait(api: APIClient, session_id: str) -> None:
    assert not header(api, session_id)
    assert not listed(api, session_id)


def test_nudged_the_chat_never_waits_and_waits_once_the_nudges_are_used_up(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
    producer_starts_page_read: None,
) -> None:
    settings.PRODUCER_MOST_NUDGES = 2
    seen: list[bool] = []

    def nudged(answer: Turn) -> Callable[[], Turn]:
        def answering() -> Turn:
            seen.append(header(api, session_id))
            return answer

        return answering

    _planned(
        producer,
        product_page_url,
        "Here's the plan.",
        # Nudged, it carries on with a tool, then stops again.
        nudged(turn(calls=[("read_ad", {"scene": None, "why": "Nudged to carry on."})])),
        "Carrying on.",
        nudged(turn(says="I couldn't carry on.")),
    )

    assert seen == [False, False]
    # The ad is unfinished and the nudges are used up: the chat waits on the owner.
    assert not Session.objects.get(pk=session_id).producer_running
    assert waits(api, session_id)


def test_a_chat_quiet_for_a_day_is_not_marked_in_the_list(
    api: APIClient, session_id: str, planned: None
) -> None:
    assert listed(api, session_id)
    Message.objects.filter(session_id=session_id).update(
        created_at=timezone.now() - timedelta(hours=25)
    )
    assert not listed(api, session_id)
    # The open chat still says so on its page.
    assert header(api, session_id)


def _waiting_chats(api: APIClient, count: int) -> None:
    for _ in range(count):
        made = api.post("/api/sessions/", {}, format="json").json()["id"]
        Message.objects.create(session_id=made, role=Message.Role.USER, text="Make blue", seq=1)
        Session.objects.filter(pk=made).update(on_hold_since=timezone.now())


def _list_queries(api: APIClient) -> tuple[int, list[dict[str, Any]]]:
    with CaptureQueriesContext(connection) as queries:
        rows = api.get("/api/sessions/").json()
    return len(queries), rows


def test_the_lists_query_count_does_not_grow_with_the_chats(api: APIClient) -> None:
    _waiting_chats(api, 1)
    few, rows = _list_queries(api)
    _waiting_chats(api, 4)
    many, more = _list_queries(api)

    assert [row["waiting"] for row in rows] == [True]
    assert [row["waiting"] for row in more] == [True] * 5
    assert many == few
