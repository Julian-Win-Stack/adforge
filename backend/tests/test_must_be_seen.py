"""The things a story needs in view reach the picture request and come back with the picture."""

from typing import Any

import pytest

from adforge import file_store
from agents import one_agent_scenes
from agents.models import ToolCall
from agents.one_agent_scenes import MUST_BE_SEEN_LINE, MUST_BE_SEEN_REMINDER, DrawScenePicture
from agents.scene_agent.draw_starting_picture import ProsePicture
from chat.models import Session
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import MUG_FRONT

SEEN = "the empty hook by the door, her wet coat"
ARGUMENTS = {
    "scene": 1,
    "real_size": "9 cm tall",
    "product_words": one_agent_scenes.NONE_IN_VIEW,
    "description": "She stops at the door.",
}


@pytest.fixture
def step(db: None) -> SceneStep:
    session = Session.objects.create()
    job = Job.start(session)
    scene = job.scenes.create(
        number=1, kind=Scene.Kind.BROLL, shows="She stops at the door.", seconds=5
    )
    call = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="draw_scene_picture",
        call_id="call-1",
        arguments=ARGUMENTS,
    )
    return SceneStep.objects.create(
        scene=scene, tool_call=call, kind=SceneStep.Kind.DRAW_SCENE_PICTURE
    )


def requested(step: SceneStep, monkeypatch: pytest.MonkeyPatch) -> str:
    """The picture request `draw` hands to the picture model."""
    sent: list[ProsePicture] = []

    def keep(_call: ToolCall, picture: ProsePicture, *_: Any, **__: Any) -> None:
        sent.append(picture)

    monkeypatch.setattr(one_agent_scenes, "draw_starting_picture", keep)
    one_agent_scenes.draw(step)
    [picture] = sent
    return picture.description


def answered(step: SceneStep) -> str:
    """What the Producer reads once the picture is drawn."""
    made = ProducedItem.objects.create(
        job=step.scene.job,
        scene=step.scene,
        step=step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file=file_store.save("made.png", MUG_FRONT),
    )
    return one_agent_scenes.finished(step, made)


def test_the_list_reaches_the_picture_and_comes_back_to_look_for(
    step: SceneStep, monkeypatch: pytest.MonkeyPatch
) -> None:
    step.tool_call.arguments = {**ARGUMENTS, "must_be_seen": f" {SEEN}. "}

    assert f"\n{MUST_BE_SEEN_LINE} {SEEN}" in requested(step, monkeypatch)
    assert MUST_BE_SEEN_REMINDER.format(seen=SEEN) in answered(step)


@pytest.mark.parametrize(
    "box",
    [
        {"must_be_seen": ""},
        {"must_be_seen": "  "},
        {"must_be_seen": "none"},
        {"must_be_seen": "None."},
        {"must_be_seen": "'none'"},
        {"must_be_seen": '"none."'},
        {},
    ],
    ids=["blank", "spaces", "none", "None.", "quoted", "double-quoted", "saved-without-the-box"],
)
def test_no_list_adds_nothing(
    step: SceneStep, monkeypatch: pytest.MonkeyPatch, box: dict[str, str]
) -> None:
    step.tool_call.arguments = {**ARGUMENTS, **box}

    assert MUST_BE_SEEN_LINE not in requested(step, monkeypatch)
    assert MUST_BE_SEEN_REMINDER.split("{seen}")[0] not in answered(step)


def test_the_draw_form_offers_the_box_without_requiring_it() -> None:
    schema = DrawScenePicture.model_json_schema()

    assert schema["properties"]["must_be_seen"]["description"]
    assert "must_be_seen" not in schema["required"]
