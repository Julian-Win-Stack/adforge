"""Two chats read pages at about the same time: each chat's full-page call, which its first
questions are written from, goes ahead of a marked screenshot that would leave it waiting on
the shared Firecrawl line (#1464)."""

import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from django.db import close_old_connections, connection
from django.db.models.signals import post_save
from pytest_django import Settings

from chat.models import Message
from gateway import service_limits
from gateway.fake import FakeModel, turn
from jobs.models import Job

from .conftest import (
    READABLE,
    SHAMPOO_PICKED,
    FakeFirecrawl,
    signed_in_client,
    which_firecrawl_call,
)

pytestmark = pytest.mark.django_db(transaction=True)

FIRST_REPLY = "This is a clarifying shampoo. Three ideas are next."


class _Line:
    """Every Firecrawl request as it starts and ends, and the most running at once."""

    def __init__(self) -> None:
        self.started: list[str | None] = []
        self.most = 0
        self._active = 0
        self._lock = threading.Lock()

    def counting(self, post: Callable[..., httpx.Response]) -> Callable[..., httpx.Response]:
        def counted(*args: Any, **kwargs: Any) -> httpx.Response:
            with self._lock:
                self._active += 1
                self.most = max(self._active, self.most)
                self.started.append(which_firecrawl_call(kwargs["json"]))
            try:
                return post(*args, **kwargs)
            finally:
                with self._lock:
                    self._active -= 1

        return counted


@pytest.fixture
def line(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> _Line:
    settings.FIRECRAWL_REQUESTS_PER_MINUTE = 600
    counted = _Line()
    monkeypatch.setattr(httpx, "post", counted.counting(httpx.post))
    return counted


@pytest.fixture
def first_replies() -> Iterator[list[str]]:
    """The chats whose first reply was posted, in order."""
    posted: list[str] = []

    def note(instance: Message, **_: Any) -> None:
        if instance.first_reply:
            posted.append(str(instance.session_id))

    post_save.connect(note, sender=Message)
    try:
        yield posted
    finally:
        post_save.disconnect(note, sender=Message)


def _script(fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("check_page", lambda _: READABLE)
    fake_model.answer_unscripted("write_first_reply", lambda _: {"text": FIRST_REPLY})
    fake_model.answer_unscripted("pick_photos", lambda _: SHAMPOO_PICKED)
    fake_model.answer_unscripted("produce", lambda _: turn(says="Ideas are on the way."))


def _start_chat() -> str:
    api = signed_in_client()
    try:
        session: str = api.post("/api/sessions/", {}, format="json").json()["id"]
        return session
    finally:
        close_old_connections()


def _send_link(session: str, link: str) -> None:
    try:
        sent = signed_in_client().post(
            f"/api/sessions/{session}/messages/", {"text": link}, format="json"
        )
        assert sent.status_code == 201, sent.json()
    finally:
        connection.close()


def _until(done: Any, seconds: float = 10) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if done():
            return True
        time.sleep(0.02)
    return False


def test_a_second_chats_first_questions_come_while_the_first_chats_screenshot_is_taken(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    settings: Settings,
    line: _Line,
    first_replies: list[str],
) -> None:
    settings.ONE_AD_AT_A_TIME = False
    settings.FIRECRAWL_CONCURRENCY = 2
    _script(fake_model)
    release = threading.Event()
    screenshots_taken: list[float] = []

    def hold_screenshot() -> None:
        assert release.wait(20)
        screenshots_taken.append(time.monotonic())

    firecrawl.before_answer["marked"] = hold_screenshot
    first, second = _start_chat(), _start_chat()
    with ThreadPoolExecutor(max_workers=2) as chats:
        try:
            one = chats.submit(_send_link, first, shampoo_page_url)
            # The first chat's screenshot holds one of the two slots.
            assert _until(lambda: first in first_replies)
            assert line.started.count("marked") == 1
            two = chats.submit(_send_link, second, shampoo_page_url)
            assert _until(lambda: second in first_replies), (
                "The second chat's first questions waited for a screenshot."
            )
            assert not screenshots_taken
        finally:
            release.set()
        one.result(timeout=30)
        two.result(timeout=30)

    assert line.most <= 2
    assert line.started.count("marked") == line.started.count("page") == 2
    for session in (first, second):
        product = Job.objects.get(session_id=session).product
        assert set(product.firecrawl["files"]) >= {"page", "marked", "product"}


def test_with_one_slot_a_read_asks_for_the_page_then_the_screenshot_then_the_record(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    settings: Settings,
    line: _Line,
    first_replies: list[str],
) -> None:
    settings.FIRECRAWL_CONCURRENCY = 1
    _script(fake_model)
    chat = _start_chat()

    _send_link(chat, shampoo_page_url)

    assert line.started == ["page", "marked", "product"]
    assert first_replies == [chat]
    assert set(Job.objects.get().product.firecrawl["files"]) >= {"page", "marked", "product"}


_WAITING_PAGE = """import os, sys
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "adforge.settings")
import django
django.setup()
import threading
from django.conf import settings
from gateway import service_limits
settings.DATABASES["default"]["NAME"] = os.environ["SERVICE_LIMIT_TEST_DB"]
never = threading.Event()
with service_limits.in_turn("firecrawl", never, threading.Event(), first_answer=True):
    print("waiting", flush=True)
    sys.stdin.read()
"""


def test_a_screenshot_leaves_the_last_slot_to_a_page_call_waiting_in_another_worker(
    settings: Settings,
) -> None:
    settings.FIRECRAWL_CONCURRENCY = 2
    settings.FIRECRAWL_REQUESTS_PER_MINUTE = 600
    worker = subprocess.Popen(
        [sys.executable, "-c", _WAITING_PAGE],
        env={**os.environ, "SERVICE_LIMIT_TEST_DB": connection.settings_dict["NAME"]},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    entered = threading.Event()

    def screenshot() -> None:
        try:
            with (
                service_limits.in_turn("firecrawl", None, threading.Event(), yields=True),
                service_limits.slot("firecrawl"),
            ):
                entered.set()
        finally:
            connection.close()

    try:
        assert worker.stdout is not None
        assert worker.stdout.readline().strip() == "waiting"
        with service_limits.slot("firecrawl"), ThreadPoolExecutor(max_workers=1) as pool:
            taken = pool.submit(screenshot)
            assert not entered.wait(0.5), "The screenshot took the last slot."
            worker.kill()
            worker.wait(timeout=10)
            taken.result(timeout=10)
        assert entered.is_set()
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=10)
        for stream in (worker.stdin, worker.stdout):
            if stream:
                stream.close()


def test_with_both_slots_free_a_screenshot_is_not_held_for_a_waiting_page_call(
    settings: Settings,
) -> None:
    settings.FIRECRAWL_CONCURRENCY = 2
    settings.FIRECRAWL_REQUESTS_PER_MINUTE = 600
    never = threading.Event()
    with service_limits.in_turn("firecrawl", never, threading.Event(), first_answer=True):
        entered = threading.Event()

        def screenshot() -> None:
            try:
                with (
                    service_limits.in_turn("firecrawl", None, threading.Event(), yields=True),
                    service_limits.slot("firecrawl"),
                ):
                    entered.set()
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(screenshot).result(timeout=10)
        assert entered.is_set()
