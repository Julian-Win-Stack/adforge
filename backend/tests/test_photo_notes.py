"""Product photo notes through the chat, with the shop and models faked."""

from collections.abc import Callable
from typing import Any

import pytest
from PIL import ImageFilter
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from gateway.fake import FakeModel
from jobs.library import library_of
from jobs.library_sheets import tile_text
from jobs.models import Job

from .conftest import (
    FACTS_OK,
    MUG_SIDE,
    NO_CHOICES,
    PRODUCT_PAGE,
    READABLE,
    HeldSteps,
    ScriptedProducer,
    handoffs,
    photo,
    plan_for_scenes,
    recorded,
    results_of,
    screenshot,
)
from .test_producer_broll import BROLL_PLAN, picture_of
from .test_producer_sees_the_page import given_tool, read  # noqa: F401 (a fixture)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_a_small_soft_photo_is_described_and_still_used_in_a_scene(
    httpserver: HTTPServer,
    fake_model: FakeModel,
    producer: ScriptedProducer,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .test_write_plan import free_plan_from

    link = httpserver.url_for("/products/mug")
    side = httpserver.url_for("/cdn/mug-side.png")
    httpserver.expect_request("/products/mug").respond_with_data(
        PRODUCT_PAGE.format(side=side), content_type="text/html"
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        screenshot(160, 200), content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-side.png").respond_with_data(
        MUG_SIDE, content_type="image/png"
    )

    fake_model.respond("check_page", READABLE)
    producer.told(link, ("read_page", {"link": link, "target_seconds": None}), "Page read.")
    (page,) = given_tool("read_page")
    assert "160 x 200 px, soft" in page["result"]
    front, side_item = library_of(Job.objects.get())
    assert tile_text(front).startswith("1.")
    assert "160 x 200 px, soft" in tile_text(front)
    assert " px, " in tile_text(side_item)
    assert len(page["pictures"]) == 1

    plan = free_plan_from(plan_for_scenes(BROLL_PLAN))
    producer.told("Plan it.", ("write_plan", plan), "Planned.")
    fake_model.respond("fact_check", FACTS_OK)
    producer.told("Go ahead.", ("create_person", {}), ("run_planning_checks", NO_CHOICES), "Ready.")
    producer.told(
        "Look at its front.", ("see", {"what": "library_item", "scene": None, "number": 1}), "Seen."
    )
    assert "160 x 200 px, soft" in results_of("see")[-1]
    picture_of(fake_model, steps, say, 2)

    [drawing] = handoffs("draw_scene_picture")
    assert front.file in drawing["pictures"]


def test_an_unmeasurable_owner_photo_keeps_its_ordinary_label_and_notifies_the_developer(
    read: None,  # noqa: F811 (the fixture)
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
    sentry_events: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def kernel_failed(*args: object) -> None:
        raise OSError("The greyscale sample could not be filtered")

    monkeypatch.setattr(ImageFilter.Kernel, "filter", kernel_failed)
    producer.told(
        "Use this one too.",
        ("use_photos", {"photos": [{"photo": 1, "shows": "the product"}]}),
        "Added.",
        photos=[("owner.png", photo(17))],
    )

    job = Job.objects.get()
    owner = job.product.photos.get(source_url="")
    labelled = next(item for item in library_of(job) if item.file == owner.file)
    assert labelled.label
    assert labelled.display_label == labelled.label and owner.pixel_note == ""
    assert any("kept without a pixel note" in text for _, text in recorded(api, session_id))
    assert ["notice", "photo_not_measured"] in [event["fingerprint"] for event in sentry_events]
