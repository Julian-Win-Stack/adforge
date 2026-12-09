"""A product link's read, through the chat: Firecrawl is asked for the marked screenshot
first, and the page text is filtered while the screenshot is still being taken (#1441)."""

import threading
import time
from collections.abc import Callable
from threading import Event
from typing import Any

import httpx
import pytest
from django.db.models.signals import post_save
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import tasks
from agents.models import ToolCall
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ModelRequest
from jobs import firecrawl as firecrawl_api
from jobs.models import Job

from .conftest import (
    KEEP_PAGE_TEXT,
    READABLE,
    SHAMPOO_PICKED,
    FakeFirecrawl,
    _which_call,
    handoffs,
    paid_for,
    recorded,
)
from .test_producer_restarts import (
    WorkerStopped,
    the_producer_died,
    the_worker_stops,
    times_paid_for,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

FILTER = "filter_page_text"


def _reads(fake_model: FakeModel, link: str) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": None})]),
        turn(says="Read it."),
    )
    fake_model.answer_unscripted("check_page", lambda _: READABLE)
    fake_model.answer_unscripted("pick_photos", lambda _: SHAMPOO_PICKED)


@pytest.mark.parametrize("read", range(3))
def test_a_fresh_read_asks_for_the_screenshot_first_then_the_page_then_the_record(
    read: int,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.FIRECRAWL_CONCURRENCY = 2
    settings.FIRECRAWL_REQUESTS_PER_MINUTE = 600
    _reads(fake_model, shampoo_page_url)
    # The screenshot's thread reaches the shared line last: only the order the read sets
    # can still send it first.
    taking = firecrawl_api.marked_screenshot

    def late_screenshot(link: str) -> tuple[dict[str, Any], bytes]:
        time.sleep(0.2)
        return taking(link)

    monkeypatch.setattr(firecrawl_api, "marked_screenshot", late_screenshot)
    active = most = 0
    lock = threading.Lock()
    started: list[str | None] = []
    post = httpx.post

    def counted_post(*args: Any, **kwargs: Any) -> httpx.Response:
        nonlocal active, most
        with lock:
            active += 1
            most = max(active, most)
            started.append(_which_call(kwargs["json"]))
        try:
            time.sleep(0.15)
            return post(*args, **kwargs)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(httpx, "post", counted_post)

    say(shampoo_page_url)

    assert started == ["marked", "page", "product"]
    assert most <= 2
    assert Job.objects.get().product.page_text_full


def test_the_text_is_filtered_while_the_screenshot_is_taken_and_the_read_is_unchanged(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    _reads(fake_model, shampoo_page_url)
    filtered = Event()
    filtered_while_held: list[bool] = []

    def filter_text(_: ModelRequest[Any]) -> dict[str, Any]:
        filtered.set()
        return KEEP_PAGE_TEXT

    def hold_screenshot() -> None:
        filtered_while_held.append(filtered.wait(10))

    fake_model.answer_unscripted(FILTER, filter_text)
    firecrawl.before_answer["marked"] = hold_screenshot

    say(shampoo_page_url)

    assert filtered_while_held == [True]
    assert paid_for().count(FILTER) == 1
    assert paid_for().count("pick_photos") == 1
    product = Job.objects.get().product
    assert "Detox" in product.page_text
    result = ToolCall.objects.get(tool="read_page").result
    assert "Kept 1 product photo" in result
    assert product.photos.count() == 1
    assert not [text for _, text in recorded(api, session_id) if "couldn't" in text]


def test_a_page_that_fails_its_check_is_never_filtered(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond(
        "produce", turn(calls=[("read_page", {"link": shampoo_page_url, "target_seconds": None})])
    )
    fake_model.respond("produce", turn(says="Send the page."))
    fake_model.answer_unscripted(
        "check_page", lambda _: {"decision": "unreadable", "reason": "It is a login form."}
    )
    firecrawl.before_answer["marked"] = lambda: time.sleep(0.3)

    say(shampoo_page_url)

    assert FILTER not in [request.purpose for request in fake_model.asked]
    assert len(firecrawl.asked("page")) == 2  # the fresh read
    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert [message for message in shown if message.get("wants_pasted_page")]


def test_a_failed_record_still_filters_the_text_without_it(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    _reads(fake_model, shampoo_page_url)
    firecrawl.answers_first(400, "No product here.", call="product")

    say(shampoo_page_url)

    assert paid_for().count(FILTER) == 1
    product = Job.objects.get().product
    assert "Detox" in product.page_text
    assert [
        text
        for _, text in recorded(api, session_id)
        if "couldn't get the shop's record of the product" in text
    ]


def test_a_read_stopped_after_the_early_filter_pays_for_nothing_twice(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
) -> None:
    _reads(fake_model, shampoo_page_url)
    fake_model.respond("produce", turn(says="Read it again."))

    def is_filter(call: ModelCall) -> bool:
        return call.purpose == FILTER and call.outcome == ModelCall.Outcome.SUCCEEDED

    firecrawl.before_answer["marked"] = lambda: time.sleep(0.3)
    with (
        the_worker_stops(post_save, ModelCall, when=is_filter, after_commit=True),
        pytest.raises(WorkerStopped),
    ):
        say(shampoo_page_url)

    the_producer_died(session_id)
    tasks.restart_dead_producers()

    assert times_paid_for(FILTER) == 1
    assert len(handoffs(FILTER)) == 1
    for call in ("page", "marked", "product"):
        assert len(firecrawl.asked(call)) == 1, call
    assert "Detox" in Job.objects.get().product.page_text
