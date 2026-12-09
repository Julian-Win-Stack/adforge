"""A saved ad can keep its old scene records while today’s Producer answers."""

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents.models import SystemNote, ToolCall
from chat import messages
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import StepFinished
from jobs.models import AgentFix, Job, ProducedItem, Scene, SceneStep

from .conftest import told_text


@pytest.mark.django_db(transaction=True)
def test_the_producer_continues_a_chat_with_an_earlier_scene_run(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    earlier_idea = "A familiar morning gets one small improvement."
    job.chosen_plan = {"idea": {"title": earlier_idea}}
    job.save(update_fields=["chosen_plan"])
    scene = job.scenes.create(
        number=1, kind=Scene.Kind.BROLL, status=Scene.Status.FINISHED, fact_checked=True
    )
    now = timezone.now()
    handoff = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="start_scene_agent",
        call_id="earlier-scene-start",
        arguments={"scene": 1},
        finished_at=now,
    )
    earlier_result = (
        "Scene 1 kept version 2. After the shop owner's message, call pass_note for scene 1 "
        "to carry it on, or leave it."
    )
    step = scene.steps.create(
        kind="scene_agent",
        tool_call=handoff,
        status=SceneStep.Status.FINISHED,
        result=earlier_result,
        finished_at=now,
    )
    parked_try = "The scene agent finishes the try it is filming"
    pause_text = (
        f"{parked_try}, then waits for you to carry it on with pass_note for scene 1, "
        "with your instruction and checked owner quotes."
    )
    pause = session.system_notes.create(kind=SystemNote.Kind.PAUSED, text=pause_text)
    fix = AgentFix.objects.create(
        step=step, door=AgentFix.Door.OWNER, is_scene_agent=True, finished_at=now
    )
    run = fix.scene_runs.create(number=1, instruction="Show the handle", clips=2, finished_at=now)
    picture = job.produced.create(
        kind=ProducedItem.Kind.STARTING_PICTURE, scene=scene, step=step, file="earlier-start.png"
    )
    for number in (1, 2):
        clip_call = ToolCall.objects.create(
            session=session,
            job=job,
            agent="scene_agent",
            agent_fix=fix,
            scene_run=run,
            tool="film",
            call_id=f"earlier-clip-{number}",
            arguments={},
            finished_at=now,
        )
        clip = job.produced.create(
            kind=ProducedItem.Kind.CLIP,
            scene=scene,
            step=step,
            version=number,
            file=f"earlier-take-{number}.mp4",
            picture=picture,
        )
        fix.tries.create(number=number, tool_call=clip_call, step=step, picture=picture, clip=clip)
    run.kept = clip
    run.save(update_fields=["kept"])
    finished = job.produced.create(kind=ProducedItem.Kind.FINISHED_AD, file="earlier-ad.mp4")
    messages.add(
        session,
        role=Message.Role.AGENT,
        ad=job.number,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, finished.file)],
    )

    path = f"/api/sessions/{session_id}/"
    opened = api.get(path)
    assert opened.status_code == 200
    assert any(
        attachment["url"].endswith(finished.file)
        for message in opened.json()["messages"]
        for attachment in message["attachments"]
    )
    cards = api.get(path + "scenes/")
    assert cards.status_code == 200
    [card] = cards.json()
    assert [version["url"].split("/")[-1] for version in card["versions"]] == [
        "earlier-take-1.mp4",
        "earlier-take-2.mp4",
    ]

    # Its last turn was given the status note, as every turn before #1426 was.
    ModelCall.objects.create(
        session_id=session.pk,
        purpose="produce",
        model="claude-opus-5-5",
        provider="anthropic",
        outcome=ModelCall.Outcome.SUCCEEDED,
        handoff={"conversation": [], "tools": [], "snapshot": "The ad as it stood."},
        attempt=1,
        duration_ms=0,
    )
    fake_model.respond(
        "produce",
        turn(calls=[("edit_scene", {"scene": 1, "overlay": "Keep it simple"})]),
        turn(says="I saved the new words."),
    )
    posted = api.post(path + "messages/", {"text": "Change the words on scene 1."}, format="json")
    assert posted.status_code == 201
    assert earlier_idea in told_text(fake_model.turns_taken[0].handoff)
    history = [
        item.text
        for item in fake_model.turns_taken[0].handoff.conversation
        if isinstance(item, StepFinished)
    ]
    assert any("version 2" in text and "scene 1" in text for text in history)
    assert any(parked_try in text for text in history)
    assert all("pass_note" not in text for text in history)
    step.refresh_from_db()
    pause.refresh_from_db()
    assert step.result == earlier_result and pause.text == pause_text
    names = {tool.name for tool in fake_model.turns_taken[-1].tools}
    assert {"draw_scene_picture", "film", "file_scene_change"} <= names
    assert not {"start_scene_agent", "pass_note"} & names
    assert api.get(path + "messages/").json()[-1]["text"] == "I saved the new words."
    change = session.tool_calls.get(tool="edit_scene")
    assert change.answer == "made", change.result
    scene.refresh_from_db()
    assert scene.overlay == "Keep it simple"
    assert scene.fact_checked
    assert run.agent_fix.tries.filter(clip__isnull=False).count() == 2
