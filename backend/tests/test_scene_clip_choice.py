"""Keep a scene's filmed clip through the scene agent and the shop owner's chat."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.db.models.signals import pre_save
from django.utils import timezone
from rest_framework.test import APIClient

from agents import pause, tasks
from agents.models import ToolCall
from agents.scene_agent.instructions import OWNER_REMAKE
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

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("current_scene_endings"),
]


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
        return turn(calls=[("keep_clip", {"try": 1, "still_wrong": "", "clean_seconds": None})])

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
    assert "Clean all the way." in results_of("keep_clip")[-1]
    assert "Clean all the way." in str(handoffs("produce")[-1])
    if not quality_checks:
        assert "You may keep this clip." in results_of("film")[-1]
        assert "It passes." not in results_of("film")[-1]
        assert AgentFixTry.objects.get().passed


def test_the_producer_gets_a_kept_clips_clean_seconds_before_cutting(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    outside = "The first and last moments show the hand covering the handle."
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": outside, "clean_seconds": [0, 1.5]})]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": outside, "clean_seconds": [0, 99]})]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": outside, "clean_seconds": None})]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": "", "clean_seconds": [0.5, 3.5]})]),
        turn(
            calls=[("keep_clip", {"try": 1, "still_wrong": outside, "clean_seconds": [0.3, 2.3]})]
        ),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    omitted, too_short, outside_clip, missing, no_explanation, kept = results_of("keep_clip")
    assert "Refused" in omitted and "clean_seconds" in omitted
    assert "at least 2 clean seconds" in too_short
    assert "within the clip" in outside_clip
    assert "mark the clean seconds" in missing
    assert "what is wrong outside" in no_explanation
    assert "Clean from 0.3 to 2.3 s." in kept and outside in kept
    producer = str(handoffs("produce")[-1])
    assert "Clean from 0.3 to 2.3 s." in producer and outside in producer
    assert "After the owner's go, decide what to do next and report the change once" in producer
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert paid_for().count("make_broll_clip") == 1


def test_a_give_up_hands_back_an_unusable_take_with_a_replacement(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    reason = "The product changes shape during the pour."
    alternative = "Film a drawn shot from the same photo with the product larger in frame."
    fake_model.respond("check_clip_product", failing(reason))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": reason})]),
        turn(calls=[("give_up", {"reason": reason, "alternative": "  "})]),
        turn(calls=[("give_up", {"reason": reason, "alternative": alternative})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    missing, blank, ended = results_of("give_up")
    assert all("Refused" in refusal and "another way" in refusal for refusal in (missing, blank))
    assert alternative in ended
    producer = str(handoffs("produce")[-1])
    assert reason in producer and alternative in producer
    assert "The scene has no usable clip and stays in the plan." in producer
    assert Scene.objects.get(number=2).status == Scene.Status.PLANNED
    assert ProducedItem.objects.filter(scene__number=2, kind=ProducedItem.Kind.CLIP).count() == 1


@pytest.mark.parametrize("tool", ["give_up", "hand_back"])
@pytest.mark.parametrize("resumed", [True, False], ids=["worker-restarts", "step-times-out"])
def test_an_ending_keeps_its_replacement_after_a_worker_interruption(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    tool: str,
    resumed: bool,
) -> None:
    reason = "The close view would invent an unseen part."
    alternative = "Film the photographed side from a lower angle."
    fake_model.respond(
        "scene_agent", turn(calls=[(tool, {"reason": reason, "alternative": alternative})])
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    before_ack = the_worker_stops(
        pre_save, ToolCall, when=lambda call: call.tool == tool and call.finished
    )
    with before_ack, pytest.raises(WorkerStopped):
        steps.run_held()

    ending = ToolCall.objects.get(tool=tool)
    assert ending.answer == "made" and not ending.finished
    assert alternative in ending.result
    if resumed:
        tasks.carry_on_after_the_worker_starts()
        run(fake_model, steps)
        ending.refresh_from_db()
        assert ending.answer == "made" and ending.finished and alternative in ending.result
    else:
        SceneStep.objects.filter(kind=SceneStep.Kind.SCENE_AGENT).update(
            seen_at=timezone.now()
            - timedelta(seconds=django_settings.STEP_FAILED_AFTER_SECONDS + 1)
        )
        fake_model.respond("produce", turn(says="I read the scene's result."))
        tasks.fail_dead_steps()

    producer = str(handoffs("produce")[-1])
    assert alternative in producer and reason in producer
    assert Scene.objects.get(number=2).status == Scene.Status.PLANNED


@pytest.mark.parametrize("tool", ["keep_clip", "give_up"])
def test_a_pending_ending_from_before_the_upgrade_can_settle(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    tool: str,
) -> None:
    arguments = (
        {"try": 1, "still_wrong": ""} if tool == "keep_clip" else {"reason": "No other view fits."}
    )
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[(tool, arguments)]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    before_execution = the_worker_stops(
        pre_save, ToolCall, when=lambda call: call.tool == tool and call.pk is not None
    )
    with before_execution, pytest.raises(WorkerStopped):
        steps.run_held()

    ending = ToolCall.objects.get(tool=tool)
    assert not ending.finished and not ending.answer
    assert ending.arguments != arguments
    # This is the shape an older deployment wrote before it stopped.
    ToolCall.objects.filter(pk=ending.pk).update(arguments=arguments)
    tasks.carry_on_after_the_worker_starts()
    run(fake_model, steps)

    ending.refresh_from_db()
    assert ending.finished and ending.answer == "made"
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert paid_for().count("make_broll_clip") == 1


@pytest.mark.parametrize("agent_chooses", [True, False])
def test_failed_clips_need_a_clean_assessment_to_finish_the_scene(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    agent_chooses: bool,
) -> None:
    finding = "The handle is covered just before the cut."
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FLOATS))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("film", {"form": {**FILM["form"], "camera": "The camera tracks the mug."}})]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": finding, "clean_seconds": [0, 3]})])
        if agent_chooses
        else turn(says="I can't think of another approach."),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    expected = Scene.Status.FINISHED if agent_chooses else Scene.Status.PLANNED
    assert Scene.objects.get(number=2).status == expected
    card = next(
        card for card in api.get(f"/api/sessions/{session_id}/scenes/").json() if card["scene"] == 2
    )
    kept = [clip for clip in card["versions"] if clip["status"] == "kept"]
    assert [(clip["number"], clip["verdict"]) for clip in kept] == (
        [(1, "fail")] if agent_chooses else []
    )
    producer = str(handoffs("produce")[-1])
    assert (finding if agent_chooses else "no usable clip") in producer
    assert all("stopped without choosing" not in text for _, text in recorded(api, session_id))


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
        turn(
            calls=[
                (
                    "keep_clip",
                    {
                        "try": 0,
                        "still_wrong": "The fingers still touch it.",
                        "clean_seconds": [0, 3],
                    },
                )
            ]
        ),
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
    outside = "The camera stalls at the start."
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": outside, "clean_seconds": [1, 4]})]),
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
    assert "Clean from 1 to 4 s." in chosen.result and outside in chosen.result
    producer = str(handoffs("produce")[-1])
    assert "Clean from 1 to 4 s." in producer and outside in producer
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
    assert "before its check finished" in str(handoffs("produce")[-1])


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
        turn(
            calls=[
                (
                    "give_up",
                    {
                        "reason": "The owner wants the original view.",
                        "alternative": "Use the shot the owner chose.",
                    },
                )
            ]
        ),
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
