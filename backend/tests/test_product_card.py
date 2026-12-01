"""The checked page starts a Product card, with outside model calls faked."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents.tasks import carry_on_after_the_worker_starts
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ModelRequest, UnusableReply
from jobs import notices, product_card
from jobs.models import Job, Product

from .conftest import (
    NO_CHOICES,
    READABLE,
    ScriptedProducer,
    chat,
    copy_every_line,
    facts_ok,
    handoffs,
    recorded,
)
from .test_page_panel import FRONT, PASTE, paste, unreadable  # noqa: F401 (fixtures)
from .test_producer_page import reading
from .test_product_shots import CHOSEN, THREE_SCENES, plan

pytestmark = pytest.mark.django_db(transaction=True)

MUG_CARD = {
    "name": "Stoneware Mug",
    "brand": "North Ceramics",
    "real_size": "350 ml, about 10 cm tall",
    "estimated": True,
    "behaviour": "Rigid stoneware that holds liquid when upright.",
}


def test_the_page_read_replies_before_its_card_is_ready(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    started = Event()
    release = Event()

    def write_card(request: ModelRequest[Any]) -> dict[str, Any]:
        assert "Hand-thrown, holds 350 ml" in request.handoff.model_dump()["page_text"]
        started.set()
        assert release.wait(20)
        return MUG_CARD

    fake_model.answer_unscripted("write_product_card", write_card)
    fake_model.respond("check_page", READABLE)
    reading(fake_model, product_page_url)

    try:
        say(f"Make an ad for {product_page_url}")
        assert started.wait(5)
        assert ("agent", "Done.") in chat(api, session_id)
        assert not Job.objects.get().product_name
    finally:
        release.set()

    job = _written()
    assert (job.product_name, job.brand, job.real_size, job.real_size_estimated) == (
        "Stoneware Mug",
        "North Ceramics",
        "350 ml, about 10 cm tall",
        True,
    )
    assert job.product_behaviour == MUG_CARD["behaviour"]
    assert not job.scenes.exists()
    assert job.session is not None
    other = Job.start(job.session)
    product_card.ensure(other)
    reading(fake_model, product_page_url)
    say("Read the same page again.")
    snapshot = handoffs("produce")[-1]["snapshot"]
    assert snapshot.count("Product card:") == 1
    assert all(value in snapshot for value in MUG_CARD.values() if isinstance(value, str))
    assert other.product_id == job.product_id
    assert product_card.card_of(other) == product_card.card_of(job)
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 1
    assert ModelCall.objects.filter(purpose="check_page").count() == 1


def test_a_real_photo_scene_gets_the_card_when_the_background_read_has_not_started(
    fake_model: FakeModel,
    product_page_url: str,
    producer: ScriptedProducer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = Event()
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": "Try a new shot."})]))
    real_photo = {**THREE_SCENES[0], "start": "real photo"}
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(release.wait)
        monkeypatch.setattr(product_card, "_reading", worker)
        try:
            producer.told(
                product_page_url,
                ("read_page", {"link": product_page_url, "target_seconds": None}),
                ("choose_ad_style", CHOSEN),
                ("plan_product_shots", plan([real_photo], product_name="Other Name")),
                ("run_planning_checks", NO_CHOICES),
                ("create_music", {"mood": "calm warm piano"}),
                (
                    "start_scene_agent",
                    {
                        "scene": 1,
                        "instruction": "Film the planned shot.",
                        "quotes": [product_page_url],
                    },
                ),
            )
            assert not Job.objects.get().product_name
            producer.steps_run()
        finally:
            release.set()

    (scene_turn,) = handoffs("scene_agent")
    given = scene_turn["conversation"][0]["text"]
    assert all(value in given for value in MUG_CARD.values() if isinstance(value, str))
    card = product_card.card_of(Job.objects.get())
    assert card.estimated and card.size_words in given
    assert card.name == "Stoneware Mug"
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 1


def test_the_card_reader_gets_the_checked_pages_screenshot(
    fake_model: FakeModel, shampoo_page_url: str, say: Callable[..., None]
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        product_card.PURPOSE,
        {
            "name": "Detox Clarifying Hair Shampoo",
            "brand": "OUAI",
            "real_size": "",
            "estimated": False,
            "behaviour": "Pours from a bottle and lathers with water.",
        },
    )
    reading(fake_model, shampoo_page_url)

    say(shampoo_page_url)

    job = _written()
    read = ModelCall.objects.get(purpose=product_card.PURPOSE)
    assert job.product_name == "Detox Clarifying Hair Shampoo"
    assert (read.job_id, read.session_id, read.tool_call_id) == (job.pk, job.session_id, None)
    assert [image["key"] for image in read.images] == [job.firecrawl["files"]["screenshot"]]


def test_a_failed_card_leaves_the_page_read_and_tells_the_producer_about_the_missing_size(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        product_card.PURPOSE,
        UnusableReply("The reader couldn't answer.", input_tokens=500, output_tokens=10),
    )
    reading(fake_model, product_page_url)
    say(product_page_url)

    job = _written()
    assert job.page_html_key and not job.real_size
    assert any(product_card.NO_KNOWN_SIZE in text for _, text in recorded(api, session_id))
    assert ("agent", "Done.") in chat(api, session_id)
    assert job.session is not None
    other = Job.start(job.session)
    assert not job.ad_warnings and not other.ad_warnings
    warnings = job.product.warnings
    assert sum(warning["kind"] == notices.PRODUCT_CARD_FAILED.name for warning in warnings) == 1

    fake_model.respond("produce", turn(says="I have the product page."))
    say("What do you have so far?")
    assert handoffs("produce")[-1]["snapshot"].count(product_card.NO_KNOWN_SIZE) == 1
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 1


def test_a_rejected_paste_cannot_supply_the_card_for_the_next_paste(
    fake_model: FakeModel,
    unreadable: str,  # noqa: F811
    paste: Callable[..., Any],  # noqa: F811
) -> None:
    fake_model.respond("check_page", READABLE, READABLE)
    fake_model.respond("copy_page_text", *[OutsideServiceDown("temporarily unavailable")] * 3)
    fake_model.respond(product_card.PURPOSE, {**MUG_CARD, "name": "Discarded Draft"}, MUG_CARD)

    failed = paste(
        "Discarded Draft\nThe early draft described a different mug.", ("front.png", FRONT)
    )
    assert failed.status_code == 201
    _wait_for(lambda: ModelCall.objects.filter(purpose=product_card.PURPOSE).exists())
    fake_model.respond("produce", turn(says="The corrected page is ready."))
    accepted = paste(PASTE, ("front.png", FRONT))
    assert accepted.status_code == 201

    job = _written()
    assert (job.product_url, job.product_name) == (unreadable, MUG_CARD["name"])
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 2


def test_worker_restart_resumes_an_accepted_page_whose_card_was_never_taken(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = Event()
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    reading(fake_model, product_page_url)

    with ThreadPoolExecutor(max_workers=1) as interrupted, monkeypatch.context() as patch:
        interrupted.submit(release.wait)
        patch.setattr(product_card, "_reading", interrupted)
        try:
            say(product_page_url)
            assert Job.objects.get().page_html_key
            interrupted.shutdown(wait=False, cancel_futures=True)
        finally:
            release.set()

    assert not ModelCall.objects.filter(purpose=product_card.PURPOSE).exists()
    carry_on_after_the_worker_starts()

    assert _written().product_name == MUG_CARD["name"]
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 1


def test_the_accepted_page_reuses_the_answer_prepared_during_its_read(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    def copy_after_the_card(request: ModelRequest[Any]) -> dict[str, Any]:
        _wait_for(lambda: ModelCall.objects.filter(purpose=product_card.PURPOSE).exists())
        assert not Job.objects.get().product_name
        return copy_every_line(request)

    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    fake_model.answer_unscripted("copy_page_text", copy_after_the_card)
    reading(fake_model, product_page_url)

    say(product_page_url)

    assert _written().product_name == MUG_CARD["name"]
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 1


def test_a_card_interrupted_during_its_model_call_isnt_paid_for_again(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    started = Event()
    release = Event()

    def interrupted() -> dict[str, Any]:
        started.set()
        release.wait(15)
        raise SystemExit

    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, interrupted, MUG_CARD)
    reading(fake_model, product_page_url)

    try:
        say(product_page_url)
        assert started.wait(15)
        assert Job.objects.get().page_html_key
    finally:
        release.set()

    assert _written().product.product_card_status == product_card.FAILED
    assert sum(request.purpose == product_card.PURPOSE for request in fake_model.asked) == 1


def _written() -> Job:
    _wait_for(
        lambda: Product.objects.filter(
            product_card_status__in=(product_card.READY, product_card.FAILED)
        ).exists()
    )
    return Job.objects.get()


def _wait_for(ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if ready():
            return
        time.sleep(0.02)
    pytest.fail("The background page read never settled its Product card")
