"""Keep or abandon a filmed take through the Producer and the owner's chat."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.db.models.signals import pre_save
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import pause, tasks
from agents.models import ToolCall
from chat.models import Attachment, Session
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs.models import AgentFixTry, ProducedItem, Scene, SceneAgentRun, SceneStep

from .archived_cards import edit_scene_fields
from .conftest import ScriptedProducer, handoffs, paid_for, results_of
from .test_one_agent_asked_changes import file_change
from .test_one_agent_film import film, keep, product_plan
from .test_one_agent_scene_pictures import recent_results
from .test_producer_auto_fix import (
    FLOATS,
    direct_plan,  # noqa: F401 (fixture)
    failing,
    keep_direct_clip,
    queue_direct_clip,
)
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def versions(api: APIClient, producer: ScriptedProducer) -> list[dict[str, Any]]:
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    return next(card["versions"] for card in cards if card["scene"] == 2)


@pytest.mark.parametrize("quality_checks", [True, False])
def test_the_producer_keeps_a_film_only_after_its_result(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    settings: Settings,
    quality_checks: bool,
) -> None:
    settings.QUALITY_CHECKS = quality_checks
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()

    scene = Scene.objects.get(number=2)
    run = SceneAgentRun.objects.get(agent_fix__step__scene=scene)
    assert run.finished_at is None and scene.status == Scene.Status.PLANNED
    assert recent_results(fake_model)[-1].pictures
    [unselected] = versions(api, producer)
    assert not unselected["in_ad"]

    keep_direct_clip(producer, 2, 1)
    [selected] = versions(api, producer)
    verdict = "pass" if quality_checks else "not_checked"
    assert (selected["verdict"], selected["status"]) == (verdict, "kept")
    assert "Clean all the way." in results_of("keep_clip")[-1]
    assert "Clean all the way." in str(handoffs("produce")[-1])


def test_the_producer_validates_clean_seconds_before_keeping_a_clip(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
) -> None:
    outside = "The first and last moments show the hand covering the handle."
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    tool = next(tool for tool in fake_model.turns_taken[-1].tools if tool.name == "keep_clip")
    assert "clean_seconds" in tool.arguments.model_json_schema()["required"]
    producer.told(
        "Keep the useful stretch.",
        keep(2, still_wrong=outside, clean_seconds=[0, 1.5]),
        keep(2, still_wrong=outside, clean_seconds=[0, 99]),
        keep(2, still_wrong=outside),
        keep(2, clean_seconds=[0.5, 3.5]),
        keep(2, still_wrong=outside, clean_seconds=[0.3, 4.8]),
        "I kept the usable take.",
    )
    too_short, outside_clip, missing, no_explanation, kept = results_of("keep_clip")
    assert "at least 2 clean seconds" in too_short
    assert "within the clip" in outside_clip
    assert "mark the clean seconds" in missing
    assert "what is wrong outside" in no_explanation
    assert "Clean from 0.3 to 4.8 s." in kept and outside in kept
    handed_back = str(handoffs("produce")[-1])
    assert "Clean from 0.3 to 4.8 s." in handed_back and outside in handed_back
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert paid_for().count("make_broll_clip") == 1


@pytest.mark.parametrize("budget_used", [False, True], ids=["tries-left", "no-tries-left"])
def test_a_short_clean_stretch_is_kept_and_the_answer_says_how_to_make_up_the_time(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    budget_used: bool,
) -> None:
    # A scene with no spoken line, so a neighbour can make up its time.
    Scene.objects.filter(number=2).update(seconds=4, line="", speaker="")
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    if budget_used:
        SceneAgentRun.objects.filter(agent_fix__step__scene__number=2).update(clips=4)

    outside = "The edge changes shape in the last second."
    producer.told("Keep the clean part.", keep(2, still_wrong=outside, clean_seconds=[0, 3]))

    [kept] = results_of("keep_clip")
    assert kept.startswith("Kept try 1 for scene 2")
    assert all(number in kept for number in (" 3 ", " 4.", " 1 "))
    assert "set_cut_windows" in kept
    assert ("3 tries left" in kept) is not budget_used
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert paid_for().count("make_broll_clip") == 1


def test_a_clean_stretch_within_half_a_second_of_the_plan_gets_no_extra_line(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
) -> None:
    # A scene with no spoken line, so a neighbour can make up its time.
    Scene.objects.filter(number=2).update(seconds=4, line="", speaker="")
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()

    outside = "The edge changes shape at the very end."
    producer.told("Keep the clean part.", keep(2, still_wrong=outside, clean_seconds=[0, 3.5]))

    kept = results_of("keep_clip")[-1]
    assert kept.startswith("Kept try 1 for scene 2")
    assert "set_cut_windows" not in kept and "planned" not in kept


def test_an_earlier_try_is_measured_against_its_restored_planned_seconds(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    proposed = product_plan()
    proposed["scenes"][1]["seconds"] = 4
    write_through_chat(producer, fake_model, product_page_url, proposed)
    scene = Scene.objects.get(number=2)
    assert scene.seconds == 4
    fake_model.answer_unscripted("produce", lambda _: turn())
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()

    producer.told(
        "Try a tighter version of the shot.",
        ("edit_scene", {"scene": 2, "scene_plan": edit_scene_fields(scene, seconds=2.5)}),
        film(2, description="The camera takes a shorter move towards the product."),
    )
    assert results_of("edit_scene")[-1].startswith("Changed the plan")
    assert results_of("film")[-1].startswith("Started")
    producer.steps.run_next()

    finding = "The reflection covers the edge later."
    producer.told("Try the first take.", keep(2, still_wrong=finding, clean_seconds=[0, 2.2]))
    kept = results_of("keep_clip")[-1]
    assert kept.startswith("Kept try 1 for scene 2")
    assert all(detail in kept for detail in ("2.2", " 4.", "set_cut_windows", "2 tries left"))
    scene.refresh_from_db()
    assert (scene.seconds, scene.status) == (4, Scene.Status.FINISHED)


def test_the_give_up_tool_says_when_giving_up_is_accepted(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
) -> None:
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    offered = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    give_up = " ".join(offered["give_up"].description.lower().split())
    assert all(
        words in give_up
        for words in ("tries are left", "different shot", "starting picture", "keep_clip")
    )
    keeping = offered["keep_clip"]
    described = " ".join(
        (
            keeping.description
            + keeping.arguments.model_json_schema()["properties"]["clean_seconds"]["description"]
        )
        .lower()
        .split()
    )
    assert all(words in described for words in ("shorter than", "film again"))


def test_giving_up_requires_an_alternative_and_leaves_the_take_on_its_card(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
) -> None:
    reason = "The product changes shape during the pour."
    alternative = "Film a drawn shot from the same photo with the product larger in frame."
    fake_model.respond("check_clip_product", failing(reason))
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    fake_model.respond("make_clip", ClipFailed("No clip came back for the second take."))
    producer.told("Film another take.", film(2), turn())
    producer.steps.run_next()
    producer.told(
        "Is there another way?",
        ("give_up", {"scene": 2, "reason": reason}),
        ("give_up", {"scene": 2, "reason": reason, "alternative": "  "}),
        ("give_up", {"scene": 2, "reason": reason, "alternative": alternative}),
        "I'll try a different shot.",
    )
    missing, blank, ended = results_of("give_up")
    assert "Refused" in missing and "alternative" in missing
    assert "Refused" in blank and "what you will do instead" in blank
    assert alternative in ended and reason in ended
    assert "ended without a new clip" in ended
    assert Scene.objects.get(number=2).status == Scene.Status.PLANNED
    [rejected] = versions(api, producer)
    assert rejected["verdict"] == "fail" and not rejected["in_ad"]


@pytest.mark.parametrize("tool", ["keep_clip", "give_up"])
def test_a_saved_scene_decision_is_replayed_after_a_worker_restart(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    say: Callable[..., None],
    tool: str,
) -> None:
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    if tool == "give_up":
        fake_model.respond("make_clip", ClipFailed("No clip came back for the second take."))
        producer.told("Film another take.", film(2), turn())
        producer.steps.run_next()
    reason = "The camera stalls at the start."
    alternative = "Film the photographed side from a lower angle."
    decision = (
        keep(2, still_wrong=reason, clean_seconds=[0.3, 4.8])
        if tool == "keep_clip"
        else (tool, {"scene": 2, "reason": reason, "alternative": alternative})
    )
    before_ack = the_worker_stops(
        pre_save, ToolCall, when=lambda call: call.tool == tool and call.finished
    )
    with before_ack, pytest.raises(WorkerStopped):
        producer.told("Decide whether to use this shot.", decision, turn())

    saved = ToolCall.objects.get(tool=tool)
    assert saved.answer == "made" and not saved.finished
    result = saved.result
    clip_posts = Attachment.objects.filter(kind=Attachment.Kind.VIDEO).count()
    film_calls = paid_for().count("make_broll_clip")
    if tool == "keep_clip":
        pause.pause(Session.objects.get(pk=producer.session_id))

    tasks.carry_on_after_the_worker_starts()
    if tool == "keep_clip":
        # Paused, the producer isn't started again: the decision waits for the owner's word.
        saved.refresh_from_db()
        assert not saved.finished
        # Its turn left from before the restart answers the owner's message.
        say("Go on.")
        assert fake_model.left("produce") == 0

    saved.refresh_from_db()
    assert saved.finished and saved.answer == "made" and saved.result.startswith(result)
    assert reason in saved.result
    if tool == "keep_clip":
        assert "Clean from 0.3 to 4.8 s." in saved.result
        assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    else:
        assert alternative in saved.result
        assert Scene.objects.get(number=2).status == Scene.Status.PLANNED
    assert Attachment.objects.filter(kind=Attachment.Kind.VIDEO).count() == clip_posts
    assert paid_for().count("make_broll_clip") == film_calls


@pytest.mark.parametrize("choose", [True, False])
def test_failed_takes_stay_unselected_until_the_producer_chooses_one(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    choose: bool,
) -> None:
    finding = "The handle is covered just before the cut."
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FLOATS))
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    producer.told("Try another angle.", film(2, description="The camera tracks the mug."), turn())
    producer.steps.run_next()

    if choose:
        producer.told(
            "Use the clean part.", keep(2, still_wrong=finding, clean_seconds=[0, 4.6]), turn()
        )
    kept = [clip for clip in versions(api, producer) if clip["in_ad"]]
    assert [(clip["number"], clip["verdict"]) for clip in kept] == ([(1, "fail")] if choose else [])
    assert Scene.objects.get(number=2).status == (
        Scene.Status.FINISHED if choose else Scene.Status.PLANNED
    )


def test_a_timed_out_film_recovers_its_saved_clip_and_waits_for_a_choice(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue_direct_clip(producer, fake_model)
    fake_model.respond("transcribe_line", WorkerStopped())
    with pytest.raises(WorkerStopped):
        producer.steps.run_next()

    saved = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP, scene__number=2)
    assert AgentFixTry.objects.get().clip is None
    step = SceneStep.objects.get(kind=SceneStep.Kind.FILM_SCENE)
    SceneStep.objects.filter(pk=step.pk).update(seen_at=timezone.now() - timedelta(hours=1))
    pending: list[tuple[int, str | None]] = []

    def queue(step_id: int, *, resume_from: str | None = None) -> None:
        pending.append((step_id, resume_from))

    with monkeypatch.context() as patch:
        patch.setattr(tasks.run_scene_step, "delay", queue)
        tasks.fail_dead_steps()
    [(step_id, resume_from)] = pending
    assert step_id == step.pk
    tasks.run_scene_step(step_id, resume_from=resume_from)

    assert AgentFixTry.objects.get().clip == saved
    assert paid_for().count("make_broll_clip") == 1
    assert not versions(api, producer)[0]["in_ad"]
    keep_direct_clip(producer, 2, 1)
    assert versions(api, producer)[0]["in_ad"]


def test_the_producer_can_look_at_and_keep_the_earlier_clip_after_a_remake(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
) -> None:
    Scene.objects.filter(number=2).update(seconds=5, line="", speaker="")
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    keep_direct_clip(producer, 2, 1)
    original = versions(api, producer)[0]

    ask = "Please keep her fingers clear of the handle."
    producer.told(ask, file_change(ask, instruction=ask), turn())
    queue_direct_clip(producer, fake_model, description="Film the pour again with a wider grip.")
    producer.steps.run_next()
    assert ask in recent_results(fake_model)[-1].text
    producer.told(
        "Compare the remake with the earlier shot.",
        ("see", {"scene": 2, "what": "version", "number": original["number"]}),
        keep(2, **{"try": 0}, still_wrong="The fingers still touch it.", clean_seconds=[0, 3]),
        turn(),
    )
    assert results_of("see")[-1].startswith("Showing scene 2")
    kept = results_of("keep_clip")[-1]
    assert "Kept the earlier clip" in kept
    # The owner asked for this take back, so the answer offers no new try.
    assert "set_cut_windows" in kept and "tries left" not in kept
    [selected] = [clip for clip in versions(api, producer) if clip["in_ad"]]
    assert selected["number"] == original["number"]


@pytest.mark.parametrize("owner_asked", [False, True], ids=["producer-remake", "owner-remake"])
def test_giving_up_a_replacement_film_keeps_the_owners_previous_clip(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    owner_asked: bool,
) -> None:
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    keep_direct_clip(producer, 2, 1)
    original = versions(api, producer)[0]

    finding = "The handle disappears while the camera moves."
    fake_model.respond("check_clip_product", failing(finding))
    if owner_asked:
        ask = "Show the mug closer in the second scene."
        producer.told(ask, file_change(ask), film(2, owner_asked=True), turn())
        assert "Asked change #1" in results_of("file_scene_change")[-1]
    else:
        queue_direct_clip(producer, fake_model, description="The camera backs away from the table.")
    producer.told("Stop filming the new view. Keep the original.", turn())
    assert SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE, status="running").exists()
    producer.steps.run_next()
    assert finding in recent_results(fake_model)[-1].text
    producer.told(
        "Keep the original instead.",
        (
            "give_up",
            {
                "scene": 2,
                "reason": "The owner wants the original view.",
                "alternative": "Keep the previous clip.",
            },
        ),
        turn(),
    )

    assert "keeps its previous clip" in results_of("give_up")[-1]
    [selected] = [clip for clip in versions(api, producer) if clip["in_ad"]]
    assert selected["url"] == original["url"]
    assert Scene.objects.get(number=2).status == Scene.Status.FINISHED
    assert paid_for().count("make_broll_clip") == 2
