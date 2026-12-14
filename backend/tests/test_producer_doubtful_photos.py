"""Doubtful page photos stay available to the planner, without an owner question.

The page may block the reader, require declared photos or supply only one photo.
The chat still plans with usable product photos; only outside services are faked.
"""

from collections.abc import Callable

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs.models import Job

from .conftest import (
    READABLE,
    SHAMPOO_PICKED,
    FakeFirecrawl,
    checked_plan,
    recorded,
    results_of,
    shampoo_picked,
)
from .test_producer_page import notices, serve_the_other_photos
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def read_then_plan(fake_model: FakeModel, link: str) -> None:
    """Script the producer to read `link` and plan straight away."""
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": None})]),
        turn(calls=[("write_plan", free_plan_from(checked_plan(product_colour=None)))]),
        turn(says="Here is the plan."),
    )
    fake_model.respond("check_page", READABLE)


def shown_photos(api: APIClient, session_id: str) -> list[list[str]]:
    """The pictures on each of the agent's messages that carry any, as the chat shows them."""
    return [
        [attached["kind"] for attached in message["attachments"]]
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        if message["role"] == "agent" and message["attachments"]
    ]


@pytest.mark.without_end_card_rules
def test_a_blocked_reader_plans_with_the_pages_declared_photos(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    serve_the_other_photos(httpserver)
    read_then_plan(fake_model, shampoo_page_url)
    # The picker saw a block page, though it named pictures anyway: none are taken from it.
    fake_model.respond(
        "pick_photos",
        shampoo_picked({"gallery_images": [8, 10, 15], "page_blocked": True}),
    )

    say(f"Make an ad for {shampoo_page_url}")

    job = Job.objects.get()
    # The page declares two links for the same photo, so only one is kept.
    assert job.product.photos.count() == 1
    assert all("Thumbnail_Hover" not in photo.source_url for photo in job.product.photos.all())
    assert ("problem", BLOCKED_NOTICE) in recorded(api, session_id)
    # Only recorded for the developer: the shop owner sees the photos and the producer's ask.
    assert ("problem", BLOCKED_NOTICE) not in notices(api, session_id)
    assert shown_photos(api, session_id) == []
    read, planning = results_of("read_page")[0], results_of("write_plan")[0]
    assert "blocked" in read and job.product.photo_worry in read
    assert "Call plan_ad now" not in read
    assert planning.startswith("Saved 3 scenes")
    assert job.scenes.count() == 3
    assert ModelCall.objects.filter(purpose="plan_ad").count() == 0


BLOCKED_NOTICE = (
    "The shop's page blocked our page reader: it showed a block or error page instead of the "
    "product, so no photos could be picked off it. Used the photos the page declares for "
    "search engines instead, which may include other products' photos and miss some of this "
    "one's."
)


@pytest.mark.without_end_card_rules
def test_a_page_with_2_or_more_photos_picked_is_planned_straight_away(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    serve_the_other_photos(httpserver)
    read_then_plan(fake_model, shampoo_page_url)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 10, 15]}))

    say(f"Make an ad for {shampoo_page_url}")

    assert results_of("read_page")[0].endswith("Kept 3 product photos.")
    assert shown_photos(api, session_id) == []
    assert Job.objects.get().scenes.count() == 3


def _no_official_photos(firecrawl: FakeFirecrawl) -> None:
    """Neither the shop nor Firecrawl lists the product's photos: official photos are kept
    whatever the picker picks (#1689)."""
    firecrawl.gives_no_shop_list()
    firecrawl.product["data"].pop("product")


def _picks_nothing(httpserver: HTTPServer, firecrawl: FakeFirecrawl) -> dict[str, object] | None:
    _no_official_photos(firecrawl)
    return shampoo_picked({"gallery_images": []})


def _picks_photos_that_wont_download(
    httpserver: HTTPServer, firecrawl: FakeFirecrawl
) -> dict[str, object] | None:
    # The shop doesn't serve I10 or I15, so the page's declared photos are used instead.
    _no_official_photos(firecrawl)
    return shampoo_picked({"gallery_images": [10, 15]})


def _picks_1_photo(httpserver: HTTPServer, firecrawl: FakeFirecrawl) -> dict[str, object] | None:
    serve_the_other_photos(httpserver)
    # I16 is a thumbnail of I8's photo, so 1 photo is kept.
    return shampoo_picked({"gallery_images": [8, 16]})


def _screenshot_fails(httpserver: HTTPServer, firecrawl: FakeFirecrawl) -> None:
    # Nothing to pick from, so the picker isn't asked.
    firecrawl.answers_first(400, "Actions failed", call="marked")
    return None


@pytest.mark.parametrize(
    ("picks", "why"),
    [
        pytest.param(_picks_nothing, "no photos could be picked off the page", id="none"),
        pytest.param(
            _picks_photos_that_wont_download,
            "no photos could be picked off the page",
            id="picked ones won't download",
        ),
        pytest.param(_picks_1_photo, "only 1 product photo was found", id="1 photo"),
        pytest.param(
            _screenshot_fails, "no photos could be picked off the page", id="no screenshot"
        ),
    ],
)
@pytest.mark.without_end_card_rules
def test_doubtful_photos_are_planned_without_waiting_for_the_owner(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    picks: Callable[[HTTPServer, FakeFirecrawl], dict[str, object] | None],
    why: str,
) -> None:
    read_then_plan(fake_model, shampoo_page_url)
    if (answer := picks(httpserver, firecrawl)) is not None:
        fake_model.respond("pick_photos", answer)

    say(f"Make an ad for {shampoo_page_url}")

    assert why in results_of("read_page")[0]
    assert shown_photos(api, session_id) == []
    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    assert ModelCall.objects.filter(purpose="plan_ad").count() == 0

    job = Job.objects.get()
    assert job.product.photos.count() == 1
    assert job.scenes.count() == 3


def test_a_pick_answered_before_pages_could_be_blocked_counts_as_not_blocked() -> None:
    # A read run again pays for no pick twice, so an answer kept from before still has to fit.
    executor = MigrationExecutor(connection)
    before = [("gateway", "0008_music")]
    executor.migrate(before)
    old = executor.loader.project_state(before).apps
    answered = {key: value for key, value in SHAMPOO_PICKED.items() if key != "page_blocked"}
    old.get_model("gateway", "ModelCall").objects.create(
        purpose="pick_photos",
        provider="openai",
        model="gpt-5",
        attempt=1,
        handoff={},
        output=answered,
        outcome="succeeded",
        duration_ms=1,
    )

    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())

    assert ModelCall.objects.get().output == {**answered, "page_blocked": False}
