"""Keep a scene's filmed clip through the scene agent and the shop owner's chat."""

from collections.abc import Callable
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.db.models.signals import pre_save
from django.utils import timezone
from rest_framework.test import APIClient

from agents import pause, tasks
from agents.models import ToolCall
from agents.scene_agent.instructions import OWNER_REMAKE
from agents.scene_agent.keep_clip import clean_section_words
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import Turn
from jobs.models import AgentFixTry, ProducedItem, Scene, SceneAgentRun, SceneStep

from .conftest import CLIP_PRODUCT_OK, HeldSteps, handoffs, paid_for, recorded, results_of
from .scene_script import make_scene_clip
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_broll import calling, run
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("quality_checks", [True, False])
def test_a_clip_is_given_back_for_the_agent_to_keep(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    settings: Any,
    quality_checks: bool,
) -> None:
    settings.QUALITY_CHECKS = quality_checks

    def choose() -> Turn:
        assert (
            SceneStep.objects.get(scene__number=2, kind=SceneStep.Kind.SCENE_AGENT).finished_at
            is None
        )
        assert Scene.objects.get(number=2).status != Scene.Status.FINISHED
        saved = ProducedItem.objects.get(kind="clip", scene__number=2)
        section = {"clean_start": 0, "clean_end": saved.seconds} if quality_checks else {}
        return turn(calls=[("keep_clip", {"try": 1, "still_wrong": "", **section})])

    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        choose,
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    assert fake_model.left("scene_agent") == 0
    card = next(
        card for card in api.get(f"/api/sessions/{session_id}/scenes/").json() if card["scene"] == 2
    )
    verdict = "pass" if quality_checks else "not_checked"
    assert [(clip["verdict"], clip["status"]) for clip in card["versions"]] == [(verdict, "kept")]
    saved = ProducedItem.objects.get(kind="clip", scene__number=2)
    section = (saved.ruling or {})["clean_section"]
    if quality_checks:
        assert section == {"start": 0, "end": saved.seconds, "outside": ""}
    else:
        assert section == {"start": None, "end": None, "outside": ""}
    assert clean_section_words(saved) in str(handoffs("produce")[-1])
    if not quality_checks:
        assert "You may keep this clip." in results_of("film")[-1]
        assert "It passes." not in results_of("film")[-1]
        assert AgentFixTry.objects.get().passed


@pytest.mark.parametrize("agent_chooses", [True, False])
def test_two_failed_clips_can_finish_the_scene_with_a_choice_explained(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    agent_chooses: bool,
) -> None:
    finding = "After that, the handle floats above the mug."
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FLOATS))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("film", {"form": {**FILM["form"], "camera": "The camera tracks the mug."}})]),
        turn(
            calls=[
                (
                    "keep_clip",
                    {"try": 1, "still_wrong": finding, "clean_start": 0.5, "clean_end": 3.5},
                )
            ]
        )
        if agent_chooses
        else turn(says="I can't think of another approach."),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    card = next(
        card for card in api.get(f"/api/sessions/{session_id}/scenes/").json() if card["scene"] == 2
    )
    [kept] = [clip for clip in card["versions"] if clip["status"] == "kept"]
    assert (kept["number"], kept["verdict"]) == (1 if agent_chooses else 2, "fail")
    told = str(handoffs("produce")[-1])
    assert (finding if agent_chooses else FLOATS) in told
    selected = ProducedItem.objects.filter(kind="clip", scene__number=2).latest("pk")
    section = (selected.ruling or {})["clean_section"]
    if agent_chooses:
        assert section == {"start": 0.5, "end": 3.5, "outside": finding}
    else:
        assert section["start"] is None and section["end"] is None
    step = SceneStep.objects.get(scene__number=2, kind=SceneStep.Kind.SCENE_AGENT)
    assert clean_section_words(selected) in step.result
    assert (
        any("stopped without choosing" in text for _, text in recorded(api, session_id))
        is not agent_chooses
    )


def test_owner_remake_can_compare_and_keep_the_earlier_clip(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    make_scene_clip(fake_model, steps, say)
    assert all(OWNER_REMAKE not in request.instructions for request in fake_model.turns_taken)
    owner_words = "Please keep her fingers clear of the handle."
    change = "Keep the fingers clear of the handle."
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "pass_note",
                    {
                        "scenes": [
                            {
                                "scene": 2,
                                "instruction": "Film the pour again with a wider grip.",
                                "quotes": [owner_words],
                                "owner_asked": True,
                                "new_asked_change": change,
                            }
                        ]
                    },
                )
            ]
        ),
        turn(says="I'll film it again."),
    )
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("look_at_try", {"number": 0})]),
        turn(calls=[("keep_clip", {"try": 0, "still_wrong": "The fingers still touch it."})]),
    )
    fake_model.respond("check_clip_product", CLIP_PRODUCT_OK)
    say(owner_words)
    run(fake_model, steps)

    assert owner_words in results_of("film")[-1]
    assert change in results_of("film")[-1]
    assert "verdict: pass" in results_of("look_at_try")[-1]
    assert any(OWNER_REMAKE in request.instructions for request in fake_model.turns_taken)
    card = next(
        card for card in api.get(f"/api/sessions/{session_id}/scenes/").json() if card["scene"] == 2
    )
    [kept] = [clip for clip in card["versions"] if clip["status"] == "kept"]
    assert kept["number"] == 1
    assert "The fingers still touch it." in str(handoffs("produce")[-1])


def test_a_kept_clip_checkpoint_is_recovered_even_while_paused(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
) -> None:
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    before_ack = the_worker_stops(
        pre_save, ToolCall, when=lambda call: call.tool == "keep_clip" and call.finished
    )
    with before_ack, pytest.raises(WorkerStopped):
        steps.run_held()
    chosen = ToolCall.objects.get(tool="keep_clip")
    assert chosen.answer == "made" and not chosen.finished
    result = chosen.result

    pause.pause(Session.objects.get(pk=session_id), wake=False)
    tasks.carry_on_after_the_worker_starts()
    run(fake_model, steps)

    chosen.refresh_from_db()
    assert chosen.finished and chosen.answer == "made"
    assert chosen.result == result
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert paid_for().count("make_broll_clip") == 1


def test_a_dead_worker_leaves_its_last_saved_clip_even_if_checking_never_finished(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from datetime import timedelta

    fake_model.respond("transcribe_line", {"text": ""}, WorkerStopped())
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("film", {"form": {**FILM["form"], "camera": "The camera tracks the mug."}})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    with pytest.raises(WorkerStopped):
        steps.run_held()
    saved = ProducedItem.objects.filter(kind="clip", scene__number=2).latest("pk")
    assert AgentFixTry.objects.latest("number").clip is None
    assert AgentFixTry.objects.filter(clip__isnull=False).count() == 1
    SceneStep.objects.filter(kind=SceneStep.Kind.SCENE_AGENT).update(
        seen_at=timezone.now() - timedelta(seconds=django_settings.STEP_FAILED_AFTER_SECONDS + 1)
    )
    calls = paid_for()
    fake_model.respond("produce", turn(says="The clip was saved before the check finished."))

    tasks.fail_dead_steps()

    assert AgentFixTry.objects.latest("number").clip == saved
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert [purpose for purpose in paid_for()[len(calls) :] if purpose != "produce"] == []
    scene = next(
        card for card in api.get(f"/api/sessions/{session_id}/scenes/").json() if card["scene"] == 2
    )
    [kept] = [clip for clip in scene["versions"] if clip["status"] == "kept"]
    assert (kept["number"], kept["verdict"]) == (2, "not_checked")
    told = str(handoffs("produce")[-1])
    assert "before its check finished" in told
    saved.refresh_from_db()
    assert clean_section_words(saved) in told
    section = (saved.ruling or {})["clean_section"]
    assert section["start"] is None and section["end"] is None


def test_stopping_a_replacement_run_preserves_the_clip_kept_before_the_step(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    make_scene_clip(fake_model, steps, say)
    kept = ProducedItem.objects.get(kind="clip", scene__number=2)

    def send_note_while_the_clip_is_filming() -> dict[str, Any]:
        owner = "Stop filming the wider view."
        fake_model.respond(
            "produce",
            turn(
                calls=[
                    (
                        "pass_note",
                        {
                            "scenes": [
                                {
                                    "scene": 2,
                                    "instruction": "Keep the original view.",
                                    "quotes": [owner],
                                }
                            ]
                        },
                    )
                ]
            ),
            turn(says="I passed the note on."),
        )
        say(owner)
        return {"state": "working"}

    fake_model.respond("collect_clip", send_note_while_the_clip_is_filming)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "The owner wants the original view."})]),
    )
    calling(
        fake_model,
        say,
        (
            "start_scene_agent",
            {"scene": 2, "instruction": "Film a wider view.", "quotes": ["Go on"]},
        ),
    )
    fake_model.answer_unscripted("produce", lambda _: turn(says="The scene is ready."))
    steps.run_held()

    assert AgentFixTry.objects.filter(clip__isnull=False).count() == 2
    latest = SceneStep.objects.filter(kind=SceneStep.Kind.SCENE_AGENT).latest("pk")
    assert SceneAgentRun.objects.filter(agent_fix__step=latest).count() == 2
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    scene = next(
        card for card in api.get(f"/api/sessions/{session_id}/scenes/").json() if card["scene"] == 2
    )
    [selected] = [clip for clip in scene["versions"] if clip["in_ad"]]
    assert selected["url"].endswith(kept.file)
