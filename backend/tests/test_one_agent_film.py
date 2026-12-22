"""The Producer films its own scenes and chooses the clips for the ad."""

from datetime import timedelta
from typing import Any, Literal

import pytest
from django.db.models.signals import post_save
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents import tasks
from agents.models import AskedChangeFiling, ToolCall
from agents.one_agent_filming import (
    FILM_END_PICTURE_HELP,
    FILM_FIRST_LOOK_RULE,
    FILM_PICTURE_HELP,
    FILM_SECONDS_HELP,
    REUSE_CLIP_RULE,
    SAME_PICTURE_REASON_BLANK,
    SHINY_DARK_FACT,
    FilmScene,
)
from agents.producer import PRODUCER
from agents.scene_prompts import (
    LIP_SYNC_LINE,
    NO_SILENT_VOCALS,
    PRODUCT_DESIGN_LINE,
    REFERENCE_START,
)
from gateway import call_observer
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import RefusedForMoney
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.pace import h3_clip_seconds
from jobs.plan_form import MUSIC_FROM_FEELING

from .conftest import (
    CLIP_PRODUCT_OK,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    WorkerStopped,
    handoffs,
    results_of,
)
from .library_photos import label, page_photo
from .test_free_scene_plan import free_from_checked, free_plan, free_scene
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_auto_fix import failing
from .test_producer_restarts import WorkerStopped as ProducerStopped
from .test_producer_restarts import the_worker_stops
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, plan
from .test_write_plan import write_through_chat as write_on_the_plan_form

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

ACTION = "The camera arcs slowly while the light crosses the handle."
SOUNDS = "Quiet room ambience and a soft tap on the table"
MOVEMENT = "Light moves along its near edge."


WHOLE_SHOT = "The mug moves through the whole shot, so a cut can't fix it."


def film(scene: int = 1, **details: Any) -> tuple[str, dict[str, Any]]:
    return "film", {
        "scene": scene,
        "description": ACTION,
        "sounds": SOUNDS,
        "product_movement": MOVEMENT,
        # Read only on a new take for an owner's change to a filmed shot (#1995). Pass
        # cut_cant_fix="" to film with the box blank.
        "cut_cant_fix": WHOLE_SHOT,
        **details,
    }


def keep(scene: int, **details: Any) -> tuple[str, dict[str, Any]]:
    if "key_moment_seconds" not in details:
        jobs = Job.objects.all()
        if (ad := details.get("ad")) is not None:
            jobs = jobs.filter(number=ad)
        job = jobs.select_related("key_moment").first()
        if job is not None and job.key_moment is not None and job.key_moment.number == scene:
            # These fixtures hold the action near the start of the clip.
            clean = details.get("clean_seconds")
            start = max(0.8, clean[0]) if clean else 0.8
            details["key_moment_seconds"] = [start, round(start + 0.6, 6)]
    return "keep_clip", {
        "scene": scene,
        "try": 1,
        "still_wrong": "",
        "clean_seconds": None,
        **details,
    }


def product_plan() -> dict[str, Any]:
    return plan(
        key_moment=1,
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
            "key_moment": arguments.get("key_moment", 1),
            "scenes": [free_from_checked(scene) for scene in arguments["scenes"]],
        },
    )


def test_the_direct_producer_uses_its_own_look_and_music_boxes() -> None:
    tools = {tool.name: tool for tool in PRODUCER.tools}
    plan = tools["write_plan"].model_fields
    music = tools["create_music"].model_fields["mood"].description

    assert plan["music_mood"].description == music == MUSIC_FROM_FEELING
    assert not plan["look"].is_required()


def test_the_producer_sends_the_ad_look_to_the_picture_service_only(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    look = "Soft side light, muted colours and small deliberate movements in a hallway."
    brief = (
        "Quiet relief at getting ready in time. Gentle piano and brushed drums. "
        "Lift when the door opens and finish cleanly, instrumental only"
    )
    planned = product_plan() | {"look": look, "music_mood": brief}
    write_through_chat(producer, fake_model, product_page_url, planned)
    fake_model.answer_unscripted("produce", lambda _: turn())

    producer.told("Draw the opening.", draw(), "The picture is underway.")
    producer.steps.run_next()
    producer.told("Film the opening.", film(), "The clip is underway.")
    producer.steps.run_next()
    producer.told("Make the planned music.", ("create_music", {}), "The music is ready.")

    assert Job.objects.get().look == look
    assert handoffs("draw_scene_picture")[0]["prompt"].endswith(look)
    assert look not in handoffs("make_broll_clip")[0]["prompt"]
    assert handoffs("make_music")[0]["prompt"] == brief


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
    assert "Scene 1" in first.text and "clips 1 of 4" in first.text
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

    ask = "Could you keep the mug still in the second scene?"
    saved_before_filming = the_worker_stops(
        post_save,
        ToolCall,
        when=lambda call: call.tool == FilmScene.name and call.started_at is None,
        after_commit=True,
    )
    with saved_before_filming, pytest.raises(ProducerStopped):
        producer.told(
            ask,
            (
                "file_scene_change",
                {
                    "scene": 2,
                    "instruction": ask,
                    "quotes": [ask],
                    "new_asked_change": ask,
                    "product_looks_wrong": False,
                },
            ),
            turn(calls=[film(2, cut_cant_fix=WHOLE_SHOT)]),
        )
    saved = ToolCall.objects.filter(tool=FilmScene.name).latest("pk")
    assert saved.started_at is None and "same_picture_reason" not in saved.arguments
    tasks.carry_on_after_the_worker_starts()
    saved.refresh_from_db()
    assert SAME_PICTURE_REASON_BLANK.format(scene=2) in saved.result
    assert saved.form_version == FilmScene.form_version
    assert not producer.steps.held
    assert len(handoffs("make_broll_clip")) == 2

    producer.told(
        "Use that frame if you can keep the mug still.",
        film(
            2,
            description="Live-action close-up of the mug on the table.",
            actions="The mug and camera stay still as light moves across the handle.",
            same_picture_reason="The frame is right. Keeping the mug still resolves the motion.",
            cut_cant_fix=WHOLE_SHOT,
        ),
        "I'm filming the still version.",
    )
    assert results_of("film")[-1].startswith("Started filming scene 2")
    assert len(producer.steps.held) == 1
    assert len(handoffs("make_broll_clip")) == 2
    producer.steps.run_next()
    assert AskedChangeFiling.objects.get().runs.get().clips == 1
    assert len(handoffs("make_broll_clip")) == 3


def test_the_same_clip_is_recovered_and_the_agent_can_keep_it_despite_the_checks(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    line = "I reach for the same cup before I open the curtains in the morning."
    planned = h3_clip_seconds(len(line.split()))
    spoken = {**MIXED_SCENES[0], "line": line, "seconds": planned}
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

    clean_end = planned - 0.4
    producer.told(
        "Use the clean part of that clip.",
        keep(1, still_wrong=fault, clean_seconds=[0, clean_end]),
        "I kept the usable part.",
    )
    [kept] = results_of("keep_clip")
    assert f"Clean from 0 to {clean_end:g} s." in kept and fault in kept
    [card] = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    [version] = card["versions"]
    assert version["in_ad"] and version["verdict"] == "fail"


def test_a_spoken_scene_kept_short_says_its_line_will_be_cut(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    line = "I reach for the same cup before I open the curtains in the morning."
    planned = h3_clip_seconds(len(line.split()))
    spoken = {**MIXED_SCENES[0], "line": line, "seconds": planned}
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[spoken]))
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told(
        "Make the presenter.", ("create_person", {"name": "presenter"}), "Portrait ready."
    )
    producer.told("Draw the opening.", draw(), "I started the drawing.")
    producer.steps.run_next()
    fake_model.respond("transcribe_line", {"text": line})
    fault = "The hand drifts away from the handle at the end."
    fake_model.respond("check_clip_product", failing(fault))
    producer.told("Film the opening.", film(), "I started the clip.")
    producer.steps.run_held()

    clean_end = planned - 1.5
    producer.told(
        "Use the clean part of that clip.",
        keep(
            1,
            still_wrong=fault,
            clean_seconds=[0, clean_end],
            seen_in_frames="The hand stops moving at second two, but the presenter keeps talking.",
            action_over_at=2,
        ),
        "I kept the usable part.",
    )
    [kept] = results_of("keep_clip")
    assert kept.startswith("Kept try 1 for scene 1")
    assert "The action cut was skipped because this clip carries the scene's spoken line." in kept
    [shortfall] = [said for said in kept.splitlines() if said.startswith("Scene 1 will play")]
    # No other shot can bring back cut words, so only a new try is offered.
    assert f"{clean_end:g}" in shortfall and "3 tries left" in shortfall
    assert f"Words of its line after {clean_end:g} seconds are cut in the join." in shortfall
    assert "set_cut_windows" not in shortfall


@pytest.mark.parametrize("stopped_after", ["receipt", "clip", "receipt with missing file"])
def test_a_later_film_recovers_its_collected_copy_of_an_earlier_paid_video(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    stopped_after: Literal["receipt", "clip", "receipt with missing file"],
) -> None:
    settings.RETRY_DELAYS_SECONDS = []
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told("Draw the opening.", draw(), "The drawing is underway.")
    producer.steps.run_next()

    fake_model.respond("collect_clip", OutsideServiceDown("The video service is unreachable."))
    producer.told("Film the opening.", film(), "The clip is underway.")
    producer.steps.run_next()
    previous = SceneStep.objects.get(kind=SceneStep.Kind.FILM_SCENE)
    assert previous.status == SceneStep.Status.FAILED
    accepted = previous.tool_call.model_calls.get(
        purpose="make_broll_clip", outcome=ModelCall.Outcome.SUCCEEDED
    )
    assert accepted.output is not None
    video_id = accepted.output["video_id"]
    assert fake_model.clips_submitted == [video_id]

    def stop_after_collection(call: ModelCall) -> None:
        assert call.purpose == "collect_broll_clip" and call.outcome == ModelCall.Outcome.SUCCEEDED
        raise WorkerStopped

    producer.told("Get the same clip when the service is back.", film(), "I started the clip.")
    with monkeypatch.context() as worker, pytest.raises(WorkerStopped):
        if stopped_after == "clip":
            fake_model.respond("check_clip_product", WorkerStopped())
        else:
            worker.setattr(call_observer, "recorded", stop_after_collection)
        producer.steps.run_next()
    current = SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exclude(pk=previous.pk).get()
    assert current.tool_call.scene_run is not None
    tried = current.tool_call.scene_run.agent_fix.tries.get(tool_call=current.tool_call)
    assert tried.step is not None and tried.clip is None
    attached = tried.step.produced.filter(kind=ProducedItem.Kind.CLIP).first()
    assert (attached is not None) == (stopped_after == "clip")
    calls = current.tool_call.model_calls
    assert not calls.filter(purpose="make_broll_clip").exists()
    collected = calls.get(purpose="collect_broll_clip", outcome=ModelCall.Outcome.SUCCEEDED)
    assert collected.handoff == {"video_id": video_id}
    assert collected.output is not None
    file = collected.output["file"]
    assert file_store.exists(file)
    if stopped_after == "receipt with missing file":
        file_store.delete(file)
    fake_model.answer_unscripted("check_clip_product", lambda _: CLIP_PRODUCT_OK)

    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    current.refresh_from_db()
    tried.refresh_from_db()
    assert fake_model.clips_submitted == [video_id]
    assert fake_model.clips_downloaded == [video_id]
    assert not calls.filter(purpose="make_broll_clip").exists()
    if stopped_after == "receipt with missing file":
        assert current.status == SceneStep.Status.FAILED
        assert "before its receipt was saved" in current.reason
        assert tried.clip is None
    else:
        assert current.status == SceneStep.Status.FINISHED, current.reason
        assert tried.clip is not None and tried.clip.file == file
        if attached is not None:
            assert tried.clip_id == attached.pk


@pytest.mark.parametrize(
    ("refused", "retry_outcome"),
    [(False, None), (True, None), (True, "lost receipt"), (True, "another refusal")],
    ids=["unknown receipt", "balance refusal", "lost retry receipt", "new balance refusal"],
)
def test_a_restarted_film_retries_only_when_a_rejection_was_recorded(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    refused: bool,
    retry_outcome: Literal["lost receipt", "another refusal"] | None,
) -> None:
    look = "Soft morning light and small, deliberate movements."
    write_through_chat(producer, fake_model, product_page_url, product_plan() | {"look": look})
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told("Draw the opening.", draw(), "The drawing is underway.")
    producer.steps.run_next()

    def stop_after_refusal(call: ModelCall) -> None:
        assert call.purpose == "make_broll_clip" and call.outcome == ModelCall.Outcome.FAILED
        raise WorkerStopped

    refusal = RefusedForMoney("The provider declined for insufficient balance.")
    fake_model.respond("make_clip", refusal if refused else WorkerStopped())
    producer.told("Film the opening.", film(), "The clip is underway.")
    with monkeypatch.context() as worker, pytest.raises(WorkerStopped):
        if refused:
            worker.setattr(call_observer, "recorded", stop_after_refusal)
        producer.steps.run_next()
    step = SceneStep.objects.get(kind=SceneStep.Kind.FILM_SCENE)
    assert step.tool_call.scene_run is not None
    assert step.tool_call.scene_run.clips == 1
    attempts = ModelCall.objects.filter(tool_call_id=step.tool_call_id, purpose="make_broll_clip")
    assert attempts.count() == int(refused)
    # Restore the saved request as it would have looked before the worker upgrade.
    tried = step.tool_call.scene_run.agent_fix.tries.get(tool_call=step.tool_call)
    assert tried.step is not None and tried.sent is not None
    shot_prompt = tried.video_prompt
    saved_prompt = shot_prompt if retry_outcome == "another refusal" else ACTION
    tried.video_prompt = f"{saved_prompt}\n\n{look}"
    tried.sent = tried.sent | {"prompt": tried.video_prompt}
    tried.save(update_fields=["video_prompt", "sent"])
    tried.step.motion_prompt = tried.video_prompt
    tried.step.save(update_fields=["motion_prompt"])

    if retry_outcome == "lost receipt":
        # The retry reaches the provider, but the app has not saved the returned ID yet.
        submit = fake_model.submit_broll

        def accepted_then_stopped(**request: Any) -> str:
            submit(**request)
            raise WorkerStopped

        with monkeypatch.context() as worker, pytest.raises(WorkerStopped):
            worker.setattr(fake_model, "submit_broll", accepted_then_stopped)
            tasks.carry_on_after_the_worker_starts()
            producer.steps.run_next()
        assert len(fake_model.clips_submitted) == 1
        assert attempts.count() == 1
    elif retry_outcome == "another refusal":
        fake_model.respond("make_clip", refusal)
        with monkeypatch.context() as worker, pytest.raises(WorkerStopped):
            worker.setattr(call_observer, "recorded", stop_after_refusal)
            tasks.carry_on_after_the_worker_starts()
            producer.steps.run_next()
        assert not fake_model.clips_submitted
        assert attempts.count() == 2

    fake_model.answer_unscripted("check_clip_product", lambda _: CLIP_PRODUCT_OK)
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    step.refresh_from_db()
    assert len(fake_model.clips_submitted) == int(refused)
    if refused and retry_outcome != "lost receipt":
        assert step.status == SceneStep.Status.FINISHED
        assert (
            step.tool_call.scene_run.agent_fix.tries.filter(
                tool_call_id=step.tool_call_id, clip__isnull=False
            ).count()
            == 1
        )
        paid = attempts.get(outcome=ModelCall.Outcome.SUCCEEDED)
        assert paid.handoff["prompt"] == shot_prompt
    else:
        assert step.status == SceneStep.Status.FAILED
        assert "before its receipt was saved" in step.reason
        assert "may have been billed" in step.reason
        assert attempts.count() == int(refused)


def test_clip_lengths_are_fitted_and_the_agent_can_end_a_run_with_no_clip(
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

    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    film_tool = tools["film"]
    assert FILM_FIRST_LOOK_RULE in film_tool.description
    assert SHINY_DARK_FACT in film_tool.description
    assert "Start independent films in one turn." not in film_tool.description
    fields = film_tool.arguments.model_fields
    assert fields["picture"].description == FILM_PICTURE_HELP
    assert fields["end_picture"].description == FILM_END_PICTURE_HELP
    assert fields["seconds"].description == FILM_SECONDS_HELP
    assert REUSE_CLIP_RULE in tools["reuse_clip"].description

    scene = Job.objects.get().scenes.get(number=1)
    scene.line = " ".join([line, line, line])
    scene.save(update_fields=["line"])
    producer.told("Film the long line.", film(seconds=1), turn())
    assert "Shorten the line or split it across scenes." in results_of("film")[-1]
    assert not producer.steps.held
    scene.line = line
    scene.save(update_fields=["line"])

    expected = h3_clip_seconds(len(line.split()))
    for asked, length in (("4", expected), (16, 15), (5, expected)):
        producer.told("Try filming the shot.", film(seconds=asked), "I started the clip.")
        assert f"Code set the clip to {length} seconds" in results_of("film")[-1]
        producer.steps.run_next()
        assert handoffs("make_broll_clip")[-1]["seconds"] == length

    producer.told("Try filming it again.", film(), "I started the clip.")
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
    assert "All four clip tries" in results_of("film")[-1]
    assert "ended without a new clip" in results_of("give_up")[-1]
    [card] = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert len(card["versions"]) == 4
    assert not any(version["in_ad"] for version in card["versions"])


@pytest.mark.parametrize(("planned", "expected"), [(None, 3), (0, 3), (19, 15)])
def test_film_fits_an_unusable_planned_length(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    planned: float | None,
    expected: int,
) -> None:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the scene.", draw(), turn())
    producer.steps.run_held()
    Job.objects.get().scenes.filter(number=1).update(seconds=planned)
    producer.told("Film the scene.", film(seconds=None), turn())
    [answer] = results_of("film")
    assert answer.startswith("Started filming")
    assert f"Code set the clip to {expected} seconds" in answer
    producer.steps.run_held()
    assert handoffs("make_broll_clip")[-1]["seconds"] == expected


@pytest.mark.parametrize(("asked", "expected"), [(None, 4), (3, 3)])
def test_film_sends_short_silent_clips_to_the_video_model(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    asked: int | None,
    expected: int,
) -> None:
    settings.QUALITY_CHECKS = False
    write_on_the_plan_form(producer, fake_model, product_page_url, free_plan(free_scene(seconds=3)))
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the scene.", draw(), turn())
    producer.steps.run_held()

    producer.told("Film the scene.", film(seconds=asked), turn())
    producer.steps.run_held()

    [request] = handoffs("make_broll_clip")
    assert request["seconds"] == expected


def test_example_film_removes_a_duplicate_and_makes_room_for_the_owners_part(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    job = Job.objects.get()
    examples = [1, 2]
    examples.extend(
        page_photo(job, label("side", "front", "green", "The mug seen from the front."))
        for _ in range(7)
    )
    producer.told(
        "Our mug has a round wooden lid. Show it in the first shot.",
        (
            "set_owner_part",
            {
                "scenes": [1],
                "part": {"what": "lid", "source": "owner's words", "looks": "A round wooden lid."},
            },
        ),
        turn(),
    )
    producer.told(
        "Check the example picks.",
        film(examples=[*examples, examples[0]]),
        film(examples=[str(examples[0]), examples[0], *examples[1:-1]]),
        turn(),
    )
    limit, duplicate = results_of("film")
    assert "at most 9 example pictures" in limit
    assert "Code removed a repeated example picture" in duplicate
    producer.steps.run_held()
    producer.told("Use all nine examples.", film(examples=examples), turn())
    assert f"Code left out example {examples[-1]} to make room" in results_of("film")[-1]
    producer.steps.run_held()
    before, after = handoffs("make_broll_clip")
    assert len(before["example_pictures"]) == len(after["example_pictures"]) == 9
    assert before["example_pictures"] == after["example_pictures"]
    for request in (before, after):
        shot, soundscape, music = request["prompt"].splitlines()
        assert shot.startswith("integrated_multimodal_description: [Shot 1] ")
        assert REFERENCE_START not in shot
        assert soundscape.startswith("overall_soundscape: ")
        assert music == "non_diegetic_music: N/A"


def test_a_line_supplies_the_clip_length_when_no_length_is_planned() -> None:
    line = "The morning light catches the glazed rim while the mug sits on the side table nearby."
    tool = FilmScene(scene=1, description=ACTION, sounds=SOUNDS)
    assert tool.clip_seconds(Scene(line=line, seconds=None)) == 7
