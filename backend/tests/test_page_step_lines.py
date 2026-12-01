"""The waiting bubble can follow a first page read before there are any scenes."""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient
from werkzeug import Request, Response

from agents.producer_page import PAGE_NOT_OPENED
from agents.tasks import carry_on_after_the_worker_starts
from chat.models import StepLine
from gateway.fake import FakeModel
from gateway.types import ModelRequest
from jobs.models import Job
from jobs.product_videos import save_videos
from jobs.watcher import watch_videos

from .conftest import LABELLED, READABLE, FakeFirecrawl, copy_every_line, shampoo_picked
from .test_producer_page import notices, reading
from .test_product_videos import picks_videos, player, tiny_mp4  # noqa: F401
from .test_scene_step_lines import _line
from .test_video_watcher import watched

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_first_page_read_reports_each_phase_until_it_ends(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    httpserver: HTTPServer,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tiny_mp4: bytes,  # noqa: F811
) -> None:
    seen: list[str | None] = []

    def during(answer: dict[str, Any]) -> Callable[[], dict[str, Any]]:
        def observe() -> dict[str, Any]:
            seen.append(_line(APIClient(), session_id))
            return answer

        return observe

    def copy(request: ModelRequest[Any]) -> dict[str, Any]:
        seen.append(_line(APIClient(), session_id))
        return copy_every_line(request)

    path = "/cdn/videos/gallery.mp4"
    httpserver.expect_request(path).respond_with_data(tiny_mp4, content_type="video/mp4")
    picks_videos.append(player(1, f"{firecrawl.shop}{path}"))
    # Falling back to the page's declared photos runs a separate photo-noting call.
    fake_model.respond("pick_photos", shampoo_picked({"page_blocked": True}))
    fake_model.respond("check_page", during(READABLE))
    fake_model.answer_unscripted("copy_page_text", copy)
    fake_model.respond("label_photo", during(LABELLED))
    fake_model.respond("watch_video", during(watched()))
    reading(fake_model, shampoo_page_url)

    say(shampoo_page_url)

    assert seen == [
        "Fetching the page",
        "Copying text and picking photos",
        "Noting the photos",
        "Watching the page's videos",
    ]
    assert _line(APIClient(), session_id) is None


def test_a_page_that_cannot_be_opened_clears_the_line_and_still_asks_for_the_page(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    session_id: str,
    settings: Settings,
) -> None:
    settings.FIRECRAWL_API_KEY = ""
    seen: list[str | None] = []

    def missing(_: Request) -> Response:
        seen.append(_line(APIClient(), session_id))
        return Response("Gone", status=404)

    httpserver.expect_request("/products/gone").respond_with_handler(missing)
    link = httpserver.url_for("/products/gone")
    reading(fake_model, link)

    say(link)

    assert seen == ["Fetching the page"]
    assert _line(api, session_id) is None
    assert [text for _, text in notices(api, session_id)] == [PAGE_NOT_OPENED]


def test_a_page_video_watched_after_the_read_shows_its_line_without_an_agent_reply(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    shampoo_page_url: str,
    say: Callable[..., None],
    session_id: str,
    tiny_mp4: bytes,  # noqa: F811
) -> None:
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    say(shampoo_page_url)
    before = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert before[-1]["role"] == "agent"
    assert _line(api, session_id) is None

    path = "/cdn/videos/later.mp4"
    httpserver.expect_request(path).respond_with_data(tiny_mp4, content_type="video/mp4")
    job = Job.objects.get(session_id=session_id)
    kept = save_videos(job, [player(1, httpserver.url_for(path))], page_url=shampoo_page_url)
    seen: list[str | None] = []

    def observe() -> dict[str, Any]:
        seen.append(_line(APIClient(), session_id, after=before[-1]["seq"]))
        return watched()

    fake_model.respond("watch_video", observe)
    watch_videos(job, job.page_text, only=kept)

    assert seen == ["Watching the page's videos"]
    assert _line(api, session_id) is None
    assert api.get(f"/api/sessions/{session_id}/messages/").json() == before


def test_a_worker_restart_clears_page_work_that_was_left_running(
    api: APIClient, session_id: str
) -> None:
    # A stopped worker cannot reach its cleanup, so the row is still active at startup.
    StepLine.objects.create(session_id=session_id, action="Fetching the page")
    assert _line(api, session_id) == "Fetching the page"

    carry_on_after_the_worker_starts()

    assert _line(api, session_id) is None
