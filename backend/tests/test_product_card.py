"""The checked page starts a Product card, with outside model calls faked."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest
from django.db import transaction
from django.db.models.signals import pre_save
from rest_framework.test import APIClient

from agents import pause
from agents.models import ToolCall
from agents.producer import PRODUCER
from agents.tasks import carry_on_after_the_worker_starts, restart_dead_producers
from chat import messages
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import AnswerTookTooLong, ModelRequest, UnusableReply
from jobs import notices, product_card
from jobs.models import Job, Product

from .conftest import (
    KEEP_PAGE_TEXT,
    NO_CHOICES,
    READABLE,
    ScriptedProducer,
    chat,
    facts_ok,
    handoffs,
    recorded,
    results_of,
)
from .test_one_agent_scene_pictures import draw
from .test_page_panel import FRONT, PASTE, paste, unreadable  # noqa: F401 (fixtures)
from .test_producer_page import reading
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, free_plan_from, plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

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
        assert not Job.objects.get().product.product_name
    finally:
        release.set()

    job = _written()
    product = job.product
    assert (
        product.product_name,
        product.brand,
        product.real_size,
        product.real_size_estimated,
    ) == (
        "Stoneware Mug",
        "North Ceramics",
        "350 ml, about 10 cm tall",
        True,
    )
    assert product.product_behaviour == MUG_CARD["behaviour"]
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


def test_a_real_photo_can_be_fitted_while_the_product_card_is_queued(
    fake_model: FakeModel,
    product_page_url: str,
    producer: ScriptedProducer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = Event()
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    real_photo = free_plan_from(plan(scenes=[MIXED_SCENES[2]], person=None, voice=None))
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(release.wait)
        monkeypatch.setattr(product_card, "_reading", worker)
        try:
            producer.told(
                product_page_url,
                ("read_page", {"link": product_page_url, "target_seconds": None}),
                ("write_plan", real_photo),
                ("run_planning_checks", NO_CHOICES),
                ("create_music", {"mood": "calm warm piano"}),
                ("use_shop_photo", {"scene": 1, "library_item": 2, "method": "crop"}),
            )
            assert not Job.objects.get().product.product_name
            producer.woken("The original shop photo is fitted.")
            assert Job.objects.get().scenes.get().current_picture() is not None
        finally:
            release.set()

    card = product_card.card_of(_written())
    producer.told("What do you know about the product?", "I can see the product card.")
    given = handoffs("produce")[-1]["snapshot"]
    assert all(value in given for value in MUG_CARD.values() if isinstance(value, str))
    assert card.estimated and card.size_words in given
    assert card.name == "Stoneware Mug"
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 1


def test_the_owners_size_correction_reaches_the_producer_and_the_next_scene(
    fake_model: FakeModel, product_page_url: str, producer: ScriptedProducer
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    producer.told(
        product_page_url, ("read_page", {"link": product_page_url, "target_seconds": None})
    )
    _written()

    corrected_size = "380 ml, 12 cm tall"
    correction = f"The mug is {corrected_size}."
    producer.told(
        correction,
        (
            "correct_product_card",
            {"line": "real_size", "value": corrected_size, "owner_quote": correction},
        ),
    )

    previous, current = [turn["snapshot"] for turn in handoffs("produce")[-2:]]
    assert MUG_CARD["real_size"] in previous
    assert corrected_size in current and MUG_CARD["real_size"] not in current
    assert product_card.card_of(Job.objects.get()).model_dump() == {
        **MUG_CARD,
        "real_size": corrected_size,
        "estimated": False,
    }

    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    go = "Go ahead and make the ad."
    producer.told(
        go,
        ("write_plan", free_plan_from(plan(scenes=[MIXED_SCENES[2]], person=None, voice=None))),
        ("run_planning_checks", NO_CHOICES),
        draw(description=f"A hand holds the mug, {corrected_size}, against the window light."),
    )
    producer.woken("The corrected proportions are in the new picture.")

    (sent,) = handoffs("draw_scene_picture")
    given = sent["prompt"]
    assert corrected_size in given and MUG_CARD["real_size"] not in given


def test_a_card_write_keeps_an_owner_correction_made_while_it_runs(
    fake_model: FakeModel, product_page_url: str, producer: ScriptedProducer
) -> None:
    reading_started = Event()
    release = Event()

    def write_card(_: ModelRequest[Any]) -> dict[str, Any]:
        reading_started.set()
        assert release.wait(30)
        return MUG_CARD

    fake_model.respond("check_page", READABLE)
    fake_model.answer_unscripted(product_card.PURPOSE, write_card)
    try:
        producer.told(
            product_page_url, ("read_page", {"link": product_page_url, "target_seconds": None})
        )
        assert reading_started.wait(5)
        correction = "The mug is 12 cm tall."
        producer.told(
            correction,
            (
                "correct_product_card",
                {"line": "real_size", "value": "12 cm tall", "owner_quote": correction},
            ),
        )
        assert product_card.card_of(Job.objects.get()).real_size == "12 cm tall"
    finally:
        release.set()

    assert product_card.card_of(_written()).model_dump() == {
        **MUG_CARD,
        "real_size": "12 cm tall",
        "estimated": False,
    }


def test_a_card_correction_is_one_card_line_supported_by_the_owner(
    fake_model: FakeModel, product_page_url: str, producer: ScriptedProducer
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    producer.told(
        product_page_url, ("read_page", {"link": product_page_url, "target_seconds": None})
    )
    _written()

    correction = "The brand is South Ceramics."
    tool = "correct_product_card"
    brand = {"line": "brand", "value": "South Ceramics", "owner_quote": correction}
    producer.told(
        correction,
        (tool, {**brand, "line": "colour"}),
        (tool, {**brand, "real_size": "12 cm tall"}),
        (tool, {**brand, "owner_quote": "The brand is West Ceramics."}),
        (tool, {**brand, "value": "West Ceramics"}),
        (tool, {**brand, "value": ""}),
    )

    assert product_card.card_of(Job.objects.get()).model_dump() == MUG_CARD
    results = results_of(tool)
    assert len(results) == 5
    assert all(result.startswith("Refused:") for result in results)
    assert "replacement words in the owner's quote" in results[3]
    assert "asked to clear" in results[4]


def test_the_owner_can_correct_one_measurement_and_clear_an_unknown_size(
    fake_model: FakeModel, product_page_url: str, producer: ScriptedProducer
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    producer.told(
        product_page_url, ("read_page", {"link": product_page_url, "target_seconds": None})
    )
    _written()

    correction = 'The mug is 4.5" tall.'
    edit = {
        "line": "real_size",
        "owner_quote": correction,
        "replaces": "about 10 cm tall",
    }
    producer.told(
        correction,
        ("correct_product_card", {**edit, "value": '5" tall'}),
        ("correct_product_card", {**edit, "value": '4.5" tall'}),
    )
    refused, _ = results_of("correct_product_card")
    assert refused.startswith("Refused:")
    card = product_card.card_of(Job.objects.get())
    assert card.real_size == '350 ml, 4.5" tall'
    assert card.estimated

    clear = "Please leave the size blank."
    producer.told(
        clear, ("correct_product_card", {"line": "real_size", "value": "", "owner_quote": clear})
    )
    assert product_card.card_of(Job.objects.get()).model_dump() == {
        **MUG_CARD,
        "real_size": "",
        "estimated": False,
    }


@pytest.mark.parametrize("kept_read_mark", [True, False])
def test_a_pending_correction_cannot_take_evidence_from_a_later_owner_message(
    fake_model: FakeModel,
    product_page_url: str,
    producer: ScriptedProducer,
    kept_read_mark: bool,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    producer.told(
        product_page_url, ("read_page", {"link": product_page_url, "target_seconds": None})
    )
    _written()
    session = Session.objects.get(pk=producer.session_id)
    correction = "The mug is 12 cm tall."
    pending = ToolCall.objects.create(
        session=session,
        agent=PRODUCER.name,
        read_up_to=session.messages.latest("seq").seq if kept_read_mark else None,
        tool="correct_product_card",
        call_id="unfinished-correction",
        why="Save the shop owner's measurement.",
        arguments={"line": "real_size", "value": "12 cm tall", "owner_quote": correction},
    )
    messages.add(session, role=Message.Role.USER, text=correction)
    the_producer_died(producer.session_id)
    fake_model.respond("produce", turn(says="I see the size you sent."))

    restart_dead_producers()

    pending.refresh_from_db()
    assert pending.finished_at is not None and pending.result.startswith("Refused:")
    assert product_card.card_of(Job.objects.get()).model_dump() == MUG_CARD


@pytest.mark.parametrize("before_commit", [True, False])
def test_a_paused_restart_reports_whether_the_correction_committed_before_the_worker_stopped(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    before_commit: bool,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    reading(fake_model, product_page_url)
    say(product_page_url)
    _written()
    correction = "The mug is 12 cm tall."
    correction_tool = "correct_product_card"
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    correction_tool,
                    {"line": "real_size", "value": "12 cm tall", "owner_quote": correction},
                )
            ]
        ),
    )
    finalizing = the_worker_stops(
        pre_save,
        ToolCall,
        when=lambda call: (
            call.tool == correction_tool
            and call.answer == "made"
            and (call.finished_at is None) == before_commit
        ),
    )
    with finalizing, pytest.raises(WorkerStopped):
        say(correction)

    checkpoint = ToolCall.objects.get(tool=correction_tool)
    assert checkpoint.finished_at is None
    size = MUG_CARD["real_size"] if before_commit else "12 cm tall"
    assert product_card.card_of(Job.objects.get()).real_size == size
    if before_commit:
        assert not checkpoint.answer and not checkpoint.result
    else:
        assert checkpoint.answer == "made" and "12 cm tall" in checkpoint.result
    reply = checkpoint.result

    pause.pause(Session.objects.get(pk=session_id))
    the_producer_died(session_id)
    restart_dead_producers()
    # Paused, the producer isn't started again: the checkpoint waits for the owner's word.
    checkpoint.refresh_from_db()
    assert checkpoint.finished_at is None
    fake_model.respond("produce", turn(says="Going on."))
    say("Go on")

    checkpoint.refresh_from_db()
    assert checkpoint.finished_at is not None
    # The call had started before the pause, so it finishes as a running call does: run
    # again if its answer wasn't committed, settled from what was if it was.
    if not before_commit:
        assert checkpoint.result == reply
    assert checkpoint.answer == "made"
    assert product_card.card_of(Job.objects.get()).real_size == "12 cm tall"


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
    assert job.product.product_name == "Detox Clarifying Hair Shampoo"
    assert (read.job_id, read.session_id, read.tool_call_id) == (job.pk, job.session_id, None)
    assert [image["key"] for image in read.images] == [job.product.firecrawl["files"]["screenshot"]]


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
    assert job.product.page_html_key and not job.product.real_size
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
    fake_model.respond("note_face", AnswerTookTooLong("The face check took too long."))
    fake_model.respond(product_card.PURPOSE, {**MUG_CARD, "name": "Discarded Draft"}, MUG_CARD)

    failed = paste(
        "Discarded Draft\nThe early draft described a different mug.", ("front.png", FRONT)
    )
    assert failed.status_code == 201
    _wait_for(lambda: ModelCall.objects.filter(purpose=product_card.PURPOSE).exists())
    fake_model.respond("produce", turn(says="The corrected page is ready."))
    accepted = paste(PASTE, ("front.png", FRONT))
    assert accepted.status_code == 201

    # The failed first paste may briefly still have a terminal card status. Wait
    # for the corrected card itself, which is saved by a separate background step.
    _wait_for(
        lambda: Product.objects.filter(
            product_name=MUG_CARD["name"], product_card_status=product_card.READY
        ).exists()
    )
    job = _written()
    assert (job.product.product_url, job.product.product_name) == (unreadable, MUG_CARD["name"])
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 2


def test_a_card_attempt_can_start_while_a_notice_updates_the_product(
    fake_model: FakeModel,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session, product_url="https://example.com/mug")
    product = job.product
    product.page_html_key = "checked-mug.html"
    product.page_text_full = "Hand-thrown stoneware mug, 350 ml."
    product.product_card_status = product_card.PENDING
    product.save(update_fields=["page_html_key", "page_text_full", "product_card_status"])
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    claiming = Event()

    def before_attempt_save(*, update_fields: frozenset[str] | None, **kwargs: Any) -> None:
        if update_fields == frozenset({"product_card_attempts"}):
            claiming.set()

    pre_save.connect(before_attempt_save, sender=Product)
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            monkeypatch.setattr(product_card, "_reading", worker)
            with transaction.atomic():
                # A shared notice keeps a warning on the Product before adding to chat.
                Product.objects.select_for_update().get(pk=product.pk)
                product_card.start(job, product.page_text_full)
                assert claiming.wait(10)
                messages.add(
                    session,
                    role=Message.Role.NOTICE,
                    level=Message.Level.INFO,
                    text="Your page was checked.",
                )
    finally:
        pre_save.disconnect(before_attempt_save, sender=Product)

    product.refresh_from_db()
    assert product.product_card_status == product_card.READY
    assert product.product_name == MUG_CARD["name"]


def test_a_restarted_card_write_keeps_the_owner_correction_for_both_ads(
    fake_model: FakeModel,
    product_page_url: str,
    producer: ScriptedProducer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = Event()
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    with ThreadPoolExecutor(max_workers=1) as interrupted, monkeypatch.context() as patch:
        interrupted.submit(release.wait)
        patch.setattr(product_card, "_reading", interrupted)
        try:
            producer.told(
                product_page_url, ("read_page", {"link": product_page_url, "target_seconds": None})
            )
            session = Session.objects.get(pk=producer.session_id)
            assert session.product.page_html_key
            Job.start(session)
            size = "12 cm tall"
            correction = f"The mug is {size}."
            producer.told(
                correction,
                (
                    "correct_product_card",
                    {"line": "real_size", "value": size, "owner_quote": correction},
                ),
            )
            assert [product_card.card_of(job).real_size for job in session.jobs.all()] == [
                size,
                size,
            ]
            snapshot = handoffs("produce")[-1]["snapshot"]
            assert snapshot.count("Product card:") == 1
            assert f"Real size: {size}" in snapshot
            assert "Ad 1" in snapshot and "Ad 2" in snapshot
            interrupted.shutdown(wait=False, cancel_futures=True)
        finally:
            release.set()

    assert not ModelCall.objects.filter(purpose=product_card.PURPOSE).exists()
    carry_on_after_the_worker_starts()

    _wait_for(
        lambda: Product.objects.filter(
            pk=session.product.pk, product_card_status=product_card.READY
        ).exists()
    )
    assert [product_card.card_of(job).model_dump() for job in session.jobs.all()] == [
        {**MUG_CARD, "real_size": size, "estimated": False},
        {**MUG_CARD, "real_size": size, "estimated": False},
    ]
    assert ModelCall.objects.filter(purpose=product_card.PURPOSE).count() == 1


def test_the_accepted_page_reuses_the_answer_prepared_during_its_read(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    def filter_after_the_card(request: ModelRequest[Any]) -> dict[str, Any]:
        _wait_for(lambda: ModelCall.objects.filter(purpose=product_card.PURPOSE).exists())
        assert not Job.objects.get().product.product_name
        return KEEP_PAGE_TEXT

    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    fake_model.answer_unscripted("filter_page_text", filter_after_the_card)
    reading(fake_model, product_page_url)

    say(product_page_url)

    assert _written().product.product_name == MUG_CARD["name"]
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
        assert Job.objects.get().product.page_html_key
    finally:
        release.set()

    assert _written().product.product_card_status == product_card.FAILED
    assert sum(request.purpose == product_card.PURPOSE for request in fake_model.asked) == 1


def test_a_deleted_session_does_not_resume_a_pending_product_card(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session, product_url="https://shop.example/mug", target_seconds=None)
    product = job.product
    product.page_html_key = "accepted.html"
    product.page_text = "A handmade mug."
    product.product_card_status = product_card.PENDING
    product.save(update_fields=["page_html_key", "page_text", "product_card_status"])

    assert api.delete(f"/api/sessions/{session_id}/").status_code == 204
    carry_on_after_the_worker_starts()
    product_card.ensure(job)

    assert not fake_model.asked
    product.refresh_from_db()
    assert product.product_card_attempts == []
    assert product.product_card_status == product_card.PENDING


def test_a_session_waits_to_be_deleted_until_its_paid_product_card_finishes(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    product_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = Event()
    release = Event()

    def write_card() -> dict[str, Any]:
        started.set()
        assert release.wait(20)
        return MUG_CARD

    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, write_card)
    reading(fake_model, product_page_url)

    with ThreadPoolExecutor(max_workers=1) as workers:
        monkeypatch.setattr(product_card, "_reading", workers)
        try:
            say(product_page_url)
            assert started.wait(10)
            assert api.delete(f"/api/sessions/{session_id}/").status_code == 409
            assert api.get(f"/api/sessions/{session_id}/").status_code == 200
        finally:
            release.set()

    assert _written().product.product_card_status == product_card.READY
    assert api.delete(f"/api/sessions/{session_id}/").status_code == 204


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
