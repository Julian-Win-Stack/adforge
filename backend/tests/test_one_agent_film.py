"""The Producer films its own scenes and chooses the clips for the ad."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import tasks
from agents.scene_forms import LIP_SYNC_LINE, NO_SILENT_VOCALS, PRODUCT_DESIGN_LINE, REFERENCE_START
from gateway.fake import FakeModel, turn
from jobs.models import Job, ProducedItem, SceneStep
from jobs.pace import h3_clip_seconds

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, WorkerStopped, handoffs, results_of
from .test_free_scene_plan import free_from_checked
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_auto_fix import failing
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, plan
from .test_write_plan import write_through_chat as write_on_the_plan_form

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

ACTION = "The camera arcs slowly while the light crosses the handle."
SOUNDS = "Quiet room ambience and a soft tap on the table"


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.ONE_AGENT = True


def film(scene: int = 1, **details: Any) -> tuple[str, dict[str, Any]]:
    return "film", {"scene": scene, "description": ACTION, "sounds": SOUNDS, **details}


def keep(scene: int, **details: Any) -> tuple[str, dict[str, Any]]:
    return "keep_clip", {
        "scene": scene,
        "try": 1,
        "still_wrong": "",
        "clean_seconds": None,
        **details,
    }


def product_plan() -> dict[str, Any]:
    return plan(
        person=None,
        voice=None,
        scenes=[
            {
                **MIXED_SCENES[1],
                "line": None,
                "sound": "music",
                "shows": shows,
            }
            for shows in (
                "The product sits on the windowsill in the light.",
                "The product is seen closer from a second angle.",
            )
        ],
    )


def write_through_chat(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, arguments: dict[str, Any]
) -> None:
    write_on_the_plan_form(
        producer,
        fake_model,
        link,
        arguments
        | {
            "idea": "Show the product in a familiar moment.",
            "scenes": [free_from_checked(scene) for scene in arguments["scenes"]],
        },
    )


@pytest.mark.real_ffmpeg
def test_the_one_agent_films_product_scenes_in_parallel_and_shows_the_joined_ad(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the starting pictures.", [draw(), draw(2)], "The pictures are underway.")
    producer.steps.run_held()

    producer.told("Film both scenes.", [film(), film(2)], "Both clips are underway.")

    assert all(answer.startswith("Started") for answer in results_of("film"))
    assert len(producer.steps.held) == 2
    producer.steps.run_next()
    first = recent_results(fake_model)[-1]
    assert "Scene 1" in first.text and "clips 1 of 2" in first.text
    assert first.pictures and "s" in first.pictures[0].label
    assert len(producer.steps.held) == 1
    producer.steps.run_next()
    assert "Scene 2" in recent_results(fake_model)[-1].text
    for request in handoffs("make_broll_clip"):
        assert PRODUCT_DESIGN_LINE in request["prompt"]
        assert REFERENCE_START in request["prompt"]
        assert NO_SILENT_VOCALS in request["prompt"]
    assert not handoffs("check_clip_product")

    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert [[version["in_ad"] for version in card["versions"]] for card in cards] == [
        [False],
        [False],
    ]

    producer.told(
        "Keep both clips and put together the ad.",
        [keep(1), keep(2)],
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here's the finished ad.",
    )
    assert all(answer.startswith("Kept try 1") for answer in results_of("keep_clip"))
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert [[version["in_ad"] for version in card["versions"]] for card in cards] == [
        [True],
        [True],
    ]
    ad = Job.objects.get().produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    messages = api.get(f"/api/sessions/{producer.session_id}/messages/").json()
    assert any(
        attachment["url"].endswith(ad.file)
        for message in messages
        for attachment in message["attachments"]
    )


def test_the_same_clip_is_recovered_and_the_agent_can_keep_it_despite_the_checks(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    line = "I reach for the same cup before I open the curtains in the morning."
    spoken = {**MIXED_SCENES[0], "line": line, "seconds": h3_clip_seconds(len(line.split()))}
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[spoken]))
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told(
        "Make the presenter.", ("create_person", {"name": "presenter"}), "Portrait ready."
    )
    producer.told("Draw the opening.", draw(), "I started the drawing.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    producer.steps.run_next()

    fake_model.respond("collect_clip", WorkerStopped())
    fake_model.respond("transcribe_line", WorkerStopped(), {"text": line.replace("cup", "glass")})
    fault = "The hand drifts briefly away from the handle."
    fake_model.respond("check_clip_product", failing(fault))
    producer.told("Film the opening.", film(), "I started the clip.")
    with pytest.raises(WorkerStopped):
        producer.steps.run_next()
    assert len(handoffs("make_broll_clip")) == 1
    assert not fake_model.clips_downloaded

    expired = timezone.now() - timedelta(hours=1)
    SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).update(seen_at=expired)
    queued: list[tuple[int, str | None]] = []

    def queue_recovery(step: int, *, resume_from: str | None = None) -> None:
        queued.append((step, resume_from))

    with monkeypatch.context() as patch:
        patch.setattr(tasks.run_scene_step, "delay", queue_recovery)
        tasks.fail_dead_steps()
    [(step, resume_from)] = queued
    with pytest.raises(WorkerStopped):
        tasks.run_scene_step(step, resume_from=resume_from)

    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    (paid,) = handoffs("make_broll_clip")
    assert f"<d>[English] {line}</d>" in paid["prompt"]
    assert LIP_SYNC_LINE in paid["prompt"]
    results = recent_results(fake_model)
    assert all(each.text for each in results)
    result = results[-1]
    assert result.pictures
    assert fault in result.text
    assert "glass" in result.text and "differ from the planned line" in result.text

    producer.told(
        "Use the clean part of that clip.",
        keep(1, still_wrong=fault, clean_seconds=[0, 2.5]),
        "I kept the usable part.",
    )
    [kept] = results_of("keep_clip")
    assert "Clean from 0 to 2.5 s." in kept and fault in kept
    [card] = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    [version] = card["versions"]
    assert version["in_ad"] and version["verdict"] == "fail"


def test_clip_limits_are_refused_and_the_agent_can_end_a_run_with_no_clip(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    line = (
        "I always pick up the same cup first thing in the morning and set it beside "
        "the kitchen window while I make breakfast."
    )
    spoken = {
        **MIXED_SCENES[0],
        "line": line,
        "seconds": h3_clip_seconds(len(line.split())),
    }
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[spoken]))
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told(
        "Make the presenter.", ("create_person", {"name": "presenter"}), "Portrait ready."
    )
    producer.told("Draw the opening.", draw(), "I started the drawing.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    producer.steps.run_next()

    producer.told(
        "Try some shorter clips.",
        [film(seconds=4), film(seconds=16), film(seconds=5)],
        "The line needs a longer clip.",
    )
    short, long, speech = results_of("film")
    assert "5 to 15 whole seconds" in short and "5 to 15 whole seconds" in long
    assert "spoken line cannot fit" in speech and "shorten or split" in speech
    assert not producer.steps.held

    for _ in range(2):
        producer.told("Try filming it now.", film(), "I started the clip.")
        producer.steps.run_next()
    producer.told(
        "Try again if you can.",
        film(),
        (
            "give_up",
            {"scene": 1, "reason": "The action failed.", "alternative": "Use another angle."},
        ),
        "I'll use another angle.",
    )
    assert "used both of its clips" in results_of("film")[-1]
    assert "ended without a new clip" in results_of("give_up")[-1]
    [card] = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert len(card["versions"]) == 2
    assert not any(version["in_ad"] for version in card["versions"])
