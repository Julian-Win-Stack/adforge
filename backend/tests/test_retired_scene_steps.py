"""Historical producer work fails normally without buying another render."""

from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.tasks import run_scene_step
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs.models import HISTORICAL_SCENE_WORK, Job, ProducedItem, SceneStep

from .conftest import recorded

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "kind",
    [
        HISTORICAL_SCENE_WORK,
        SceneStep.Kind.CLIP,
        SceneStep.Kind.STARTING_PICTURE,
        SceneStep.Kind.LINE_AUDIO,
        SceneStep.Kind.TRANSCRIPT,
    ],
)
def test_retired_producer_step_fails_without_another_payment(
    api: APIClient, session_id: str, fake_model: FakeModel, kind: str
) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    scene = job.scenes.create(number=1, line="See our mug.")
    call = ToolCall.objects.create(
        session_id=session_id,
        job=job,
        agent="producer",
        tool="make_clip",
        call_id="retired",
        arguments={},
        finished_at=timezone.now(),
    )
    audio = scene.produced.create(
        job=job,
        kind=ProducedItem.Kind.LINE_AUDIO,
        version=1,
        file="historical/line.wav",
        seconds=4.0,
    )
    picture = scene.produced.create(
        job=job,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=1,
        file="historical/picture.png",
    )
    step = scene.steps.create(
        tool_call=call,
        kind=kind,
        status=SceneStep.Status.RUNNING,
        made_from=audio,
        picture=picture,
        **SceneStep.snapshot(scene),
    )
    paid = ModelCall.objects.create(
        job=job,
        tool_call=call,
        purpose="make_talking_clip",
        provider="heygen",
        model="heygen/avatar-iv",
        outcome=ModelCall.Outcome.SUCCEEDED,
        attempt=1,
        duration_ms=10,
        handoff={},
        output={"video_id": "video-1"},
        cost_usd=Decimal("0.50"),
    )
    # The real worker boundary must report a normal failed step, even though the old
    # provider's purpose no longer exists. Keep the producer parked during recovery.
    session = job.session
    assert session is not None
    session.producer_running = True
    session.producer_seen_at = timezone.now()
    session.save(update_fields=["producer_running", "producer_seen_at"])

    run_scene_step(step.pk)

    step.refresh_from_db()
    assert step.status == SceneStep.Status.FAILED
    assert "retired" in step.result
    label = "clip" if kind == HISTORICAL_SCENE_WORK else kind.replace("_", " ")
    refused = (
        "problem",
        f"Scene 1's {kind} step belongs to the retired scene-agent path, so it was not run.",
    )
    expected = [refused] + (
        [("problem", f"Scene 1's {label} couldn't be made: the video model couldn't make it.")]
        if kind in {HISTORICAL_SCENE_WORK, SceneStep.Kind.CLIP, SceneStep.Kind.STARTING_PICTURE}
        else []
    )
    assert recorded(api, session_id) == expected
    assert list(job.model_calls.values_list("pk", "cost_usd")) == [(paid.pk, Decimal("0.50"))]
    assert not fake_model.clips_submitted


@pytest.mark.parametrize("child_kind", [SceneStep.Kind.CLIP, SceneStep.Kind.TRANSCRIPT])
def test_retired_parent_and_child_end_without_a_second_payment_after_worker_restart(
    fake_model: FakeModel,
    session_id: str,
    child_kind: str,
) -> None:
    from agents import tasks

    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    scene = job.scenes.create(number=1, line="See our mug.")
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="start_scene_agent",
        call_id="retired-parent",
        arguments={"scene": 1},
    )
    parent = scene.steps.create(tool_call=call, kind=HISTORICAL_SCENE_WORK)
    child_call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="scene_agent",
        tool="film",
        call_id="retired-child",
        arguments={},
    )
    child = scene.steps.create(tool_call=child_call, kind=child_kind)
    paid = ModelCall.objects.create(
        job=job,
        tool_call=child_call,
        purpose="make_broll_clip",
        provider="creatify",
        model="creatify/boreal-h3",
        outcome=ModelCall.Outcome.SUCCEEDED,
        attempt=1,
        duration_ms=10,
        handoff={},
        output={"video_id": "earlier-render"},
        cost_usd=Decimal("0.20"),
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    tasks.carry_on_after_the_worker_starts()
    # A stale delivery after startup must also leave both old records alone.
    tasks.run_scene_step(child.pk)
    tasks.run_scene_step(parent.pk)

    parent.refresh_from_db()
    child.refresh_from_db()
    assert parent.status == child.status == SceneStep.Status.FAILED
    assert "restarted" in parent.result and "restarted" in child.result
    assert ModelCall.objects.filter(job=job).values_list("pk", flat=True).get() == paid.pk
    assert not fake_model.clips_submitted


@pytest.mark.parametrize("last_has_clip", [False, True], ids=["no-clip", "kept-receipt"])
def test_a_retired_running_step_counts_only_its_saved_attempts(
    session_id: str, last_has_clip: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agents import asked_changes, tasks
    from agents.models import AskedChange, AskedChangeFiling, AskedChangeScene
    from chat import messages
    from chat.models import Message
    from jobs.models import AgentFix

    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    original = "The handle faces the window."
    tentative = "The handle faces the lens."
    scene = job.scenes.create(number=1, line="See the mug.", shows=tentative, overlay="New copy")
    coverage = AskedChangeScene.objects.create(
        change=AskedChange.objects.create(
            session=session, number=1, description="Show the handle."
        ),
        scene=scene,
    )
    parent = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="start_scene_agent",
        call_id="old-step",
        arguments={},
    )
    step = scene.steps.create(tool_call=parent, kind=HISTORICAL_SCENE_WORK)
    messages.add(
        session,
        role=Message.Role.NOTICE,
        step=messages.StepSignal(1, Message.StepKind.CLIP, Message.StepState.STARTED, ad=1),
    )
    fixing = AgentFix.objects.create(step=step, door=AgentFix.Door.OWNER, is_scene_agent=True)
    for number in (1, 2, 3):
        owner = messages.add(session, role=Message.Role.USER, text=f"Show the handle {number}.")
        note = ToolCall.objects.create(
            session=session,
            job=job,
            agent="producer",
            tool="pass_note",
            call_id=f"old-note-{number}",
            arguments={},
        )
        filing = AskedChangeFiling.objects.create(
            coverage=coverage, owner_message=owner, tool_call=note, instruction="Show the handle."
        )
        run = fixing.scene_runs.create(
            number=number,
            instruction=filing.instruction,
            asked_filing=filing,
            finished_at=timezone.now() if number < 3 else None,
            reason="Already recorded" if last_has_clip and number == 3 else "",
            scene_edits={"shows": [original, tentative], "overlay": ["First", "Tentative"]}
            if number == 3
            else {},
        )
        if number < 3 or last_has_clip:
            filmed = ToolCall.objects.create(
                session=session,
                job=job,
                agent="scene_agent",
                tool="film",
                call_id=f"old-film-{number}",
                arguments={},
            )
            clip = scene.produced.create(
                job=job,
                step=step,
                kind=ProducedItem.Kind.CLIP,
                version=number,
                file=f"old-{number}.mp4",
            )
            fixing.tries.create(
                number=number, tool_call=filmed, clip=clip, sent={"scene_run": run.pk}
            )

    assert [past.number for past in asked_changes.tries_for(coverage)] == [1, 2, 3]
    saved_clips = list(fixing.tries.values_list("clip_id", flat=True))
    monkeypatch.setattr(tasks, "wake_producer", lambda *_: None)
    tasks.carry_on_after_the_worker_starts()

    step.refresh_from_db()
    run.refresh_from_db()
    scene.refresh_from_db()
    assert step.status == SceneStep.Status.FAILED
    assert run.step_failed and run.finished_at is not None
    assert run.reason == ("Already recorded" if last_has_clip else step.reason)
    assert (scene.shows, scene.overlay) == (tentative if last_has_clip else original, "New copy")
    assert list(
        session.messages.filter(step_kind=Message.StepKind.CLIP).values_list(
            "step_state", flat=True
        )
    ) == [Message.StepState.STARTED, Message.StepState.NOT_MADE]
    assert list(fixing.tries.values_list("clip_id", flat=True)) == saved_clips
    latest = messages.add(session, role=Message.Role.USER, text="Show the handle this time.")
    assert bool(asked_changes.closed_refusal(coverage, latest)) is last_has_clip
    assert [past.number for past in asked_changes.tries_for(coverage)] == (
        [1, 2, 3] if last_has_clip else [1, 2]
    )
