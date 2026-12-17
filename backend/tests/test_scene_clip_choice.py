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
from agents.one_agent_filming import (
    GIVE_UP_ADVICE,
    KEEP_CLIP_RULE,
    KEY_MOMENT_HELP,
    SHINY_DARK_FACT,
)
from agents.scene_agent.keep_clip import CLEAN_SECONDS_HELP
from chat.models import Attachment, Session
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs.assembly import FRAME_RATE
from jobs.models import AgentFixTry, ProducedItem, Scene, SceneAgentRun, SceneStep

from .archived_cards import edit_scene_fields
from .conftest import ScriptedProducer, handoffs, paid_for, recorded, results_of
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


@pytest.mark.parametrize(
    ("bounds", "finding", "notes", "clean"),
    [
        ([0, 1.5], "The handle is covered later.", ("at most 1.5 seconds",), (0, 1.5)),
        ([0, 1 / FRAME_RATE], "", (f"at most {1 / FRAME_RATE:g} seconds",), (0, 1 / FRAME_RATE)),
        ([99, -1], "The last moments drift.", ("Code set the clean seconds to 0-5 s",), (0, 5)),
        ([0.5, 3.5], "", ("No flaw named outside the clean seconds.",), (0.5, 3.5)),
    ],
)
def test_the_producer_fits_clean_seconds_and_keeps_the_clip(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    bounds: list[float],
    finding: str,
    notes: tuple[str, ...],
    clean: tuple[float, float],
) -> None:
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    tool = tools["keep_clip"]
    assert "clean_seconds" in tool.arguments.model_json_schema()["required"]
    fields = tool.arguments.model_fields
    # A shiny surface going dark is told where the Producer says what looks wrong (#1620).
    assert SHINY_DARK_FACT in (fields["seen_in_frames"].description or "")
    assert fields["clean_seconds"].description == CLEAN_SECONDS_HELP
    assert fields["key_moment_seconds"].description == KEY_MOMENT_HELP
    assert KEEP_CLIP_RULE in tool.description
    assert GIVE_UP_ADVICE in tools["give_up"].description
    producer.told(
        "Keep the useful stretch.",
        keep(2, still_wrong="The end drifts."),
        keep(2, clean_seconds=[99, 100]),
        keep(2, clean_seconds=[0, 0.5 / FRAME_RATE]),
        keep(2, still_wrong=finding, clean_seconds=bounds),
        "I kept the usable take.",
    )
    missing, outside, too_brief, answer = results_of("keep_clip")
    assert "mark the clean seconds" in missing
    assert "within the clip" in outside
    assert "at least one frame of the ad" in too_brief
    assert answer.startswith("Kept try 1 for scene 2")
    assert all(note in answer for note in notes)
    scene = Scene.objects.get(number=2)
    assert scene.status == Scene.Status.FINISHED
    assert scene.clean_seconds is not None
    assert (scene.clean_seconds["start"], scene.clean_seconds["end"]) == clean
    assert paid_for().count("make_broll_clip") == 1


@pytest.mark.parametrize(
    ("end", "tries", "note"),
    [
        (3.8, 1, "film again (3 tries left)"),
        (3.8, 4, "let a neighbouring scene"),
        (4.5, 1, ""),
    ],
)
def test_a_short_clean_stretch_can_be_kept_without_another_try(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    end: float,
    tries: int,
    note: str,
) -> None:
    Scene.objects.filter(number=2).update(seconds=5, line="", sound="music")
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    if tries == 4:
        SceneAgentRun.objects.filter(agent_fix__step__scene__number=2).update(clips=tries)
    producer.told(
        "Keep the best stretch.",
        keep(2, still_wrong="The edge changes shape in the last moments.", clean_seconds=[0, end]),
    )
    [answer] = results_of("keep_clip")
    assert answer.startswith("Kept try 1 for scene 2")
    if note:
        assert "Scene 2 will play 3.8 seconds of its planned 5." in answer
        assert "set_cut_windows" in answer and note in answer
    else:
        assert "will play" not in answer
    assert ("film again" in answer) == (end == 3.8 and tries == 1)
    assert paid_for().count("make_broll_clip") == 1


def test_an_earlier_try_is_kept_against_its_restored_planned_seconds(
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
    answer = results_of("keep_clip")[-1]
    assert answer.startswith("Kept try 1 for scene 2")
    assert "Scene 2 will play 2.2 seconds of its planned 4." in answer
    assert "2 tries left" in answer
    scene.refresh_from_db()
    assert (scene.seconds, scene.status) == (4, Scene.Status.FINISHED)


@pytest.mark.parametrize("earlier_spoken", [True, False])
def test_action_cut_uses_the_earlier_takes_restored_sound_choice(
    direct_plan: None,  # noqa: F811
    producer: ScriptedProducer,
    fake_model: FakeModel,
    settings: Settings,
    earlier_spoken: bool,
) -> None:
    settings.QUALITY_CHECKS = False
    scene = Scene.objects.get(number=2)
    original_line = scene.line
    spoken: dict[str, object] = {"line": original_line, "speaker": scene.speaker}
    # Keep the same speaker assignment so only the line and sound choice change.
    silent: dict[str, object] = {"line": None, "speaker": scene.speaker}

    def edit_sound(choices: dict[str, object]) -> None:
        scene.refresh_from_db()
        producer.told(
            "Try this sound choice for the scene.",
            ("edit_scene", {"scene": 2, "scene_plan": edit_scene_fields(scene, **choices)}),
        )
        assert results_of("edit_scene")[-1].startswith("Changed the plan")

    if not earlier_spoken:
        edit_sound(silent)
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    edit_sound(silent if earlier_spoken else spoken)
    queue_direct_clip(producer, fake_model, description="The camera approaches from above.")
    producer.steps.run_next()

    producer.told(
        "Keep the earlier take.",
        keep(2, action_over_at=2, seen_in_frames="The camera settles at second two."),
    )

    [answer] = results_of("keep_clip")
    assert answer.startswith("Kept try 1 for scene 2")
    scene.refresh_from_db()
    if earlier_spoken:
        assert scene.line == original_line
        assert scene.clean_seconds is None
        assert "this clip carries the scene's spoken line" in answer
    else:
        assert scene.line == ""
        assert scene.clean_seconds is not None
        assert (scene.clean_seconds["start"], scene.clean_seconds["end"]) == (0, 2.5)
        assert "The kept stretch is 0 to 2.5 s" in answer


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
    assert recorded(api, producer.session_id, kind="scene_without_clip")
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
    answer = results_of("keep_clip")[-1]
    assert "Kept the earlier clip" in answer
    assert "will play 3 seconds" in answer
    assert "film again" not in answer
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
        producer.told(
            ask,
            file_change(ask),
            film(2, owner_asked=True, same_picture_reason="A push in brings the mug closer."),
            turn(),
        )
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
