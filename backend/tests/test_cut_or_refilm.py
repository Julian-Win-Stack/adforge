"""At an owner's fix the Producer is handed the filmed shot so it can cut instead (#1995)."""

import io
from typing import Any

import PIL.Image
import pytest

from adforge import file_store
from agents import cut_or_refilm, picture_budget, see
from agents.loop import Refused
from agents.models import AskedChangeFiling, ToolCall
from agents.one_agent_filming import CUT_CANT_FIX_FORM_VERSION, FilmScene
from chat.models import Session
from gateway.models import ModelCall
from jobs import assembly, card_versions
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene(session_id: str) -> Scene:
    job = Job.start(Session.objects.get(pk=session_id))
    job.scenes.create(number=1, kind=Scene.Kind.SILENT)
    return job.scenes.create(number=2, kind=Scene.Kind.SILENT)


def _clip(scene: Scene, monkeypatch: pytest.MonkeyPatch, seconds: float) -> ProducedItem:
    clip = scene.produced.create(
        job=scene.job, kind=ProducedItem.Kind.CLIP, file="clip.mp4", version=1, seconds=seconds
    )
    picture = io.BytesIO()
    PIL.Image.new("RGB", (8, 8)).save(picture, "JPEG")
    frames = [
        {"times": [round(i / 5, 2)], "key": file_store.save(f"frame-{i}.jpg", picture.getvalue())}
        for i in range(round(seconds * 5))
    ]
    monkeypatch.setattr(card_versions, "last_selected_clip", lambda _: clip)
    monkeypatch.setattr(see, "frames", lambda _: frames)
    return clip


def _handed(scene: Scene, room: int = 25) -> tuple[str, list[str]]:
    text, pictures = cut_or_refilm.hand_over(scene, cut_or_refilm.shot(scene), room=room)
    return text, [picture.label for picture in pictures]


def test_a_filmed_scene_hands_over_every_frame_its_timing_and_the_advice(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = _clip(scene, monkeypatch, 3)
    scene.job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD,
        file="ad.mp4",
        version=1,
        seconds=16.1,
        cuts=[
            {"scene": 1, "clip": 0, "clip_start": 0, "clip_end": 5.4, "start": 0, "end": 5.4},
            {
                "scene": 2,
                "clip": clip.pk,
                "clip_start": 0,
                "clip_end": 2.7,
                "start": 5.4,
                "end": 8.1,
            },
        ],
    )

    text, labels = _handed(scene)

    assert len(labels) == 15
    assert labels[:2] == [
        "Scene 2's current clip, Frame at 0 s",
        "Scene 2's current clip, Frame at 0.2 s",
    ]
    facts = text.splitlines()
    assert " 3 seconds" in facts[0]
    assert "0 to 2.7" in facts[1] and "5.4 to 8.1" in facts[1]
    assert "16.1" in facts[2]
    assert f"{assembly.minimum_film_seconds(opening=False):g}" in facts[3]
    assert facts[-1] == cut_or_refilm.ADVICE.format(around=cut_or_refilm.AD_AROUND_SECONDS)


def test_the_opening_shot_not_yet_joined_gets_its_floor_its_window_and_fits_the_room(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    opening = scene.job.scenes.get(number=1)
    clip = _clip(opening, monkeypatch, 8)
    opening.cut_window = {"clip": clip.pk, "start": 0.4, "end": 6.2}
    opening.save(update_fields=["cut_window"])

    text, labels = _handed(opening)

    facts = text.splitlines()
    assert "0.4 to 6.2" in facts[1]
    assert f"{assembly.minimum_film_seconds(opening=True):g}" in facts[2]
    assert len(labels) == 20
    assert labels[0] == "Scene 1's current clip, Frames at 0 s, 0.2 s, left to right"


def test_frames_that_cannot_be_cut_or_find_no_room_leave_the_facts_and_how_to_see_them(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clip(scene, monkeypatch, 3)
    with_frames, _ = _handed(scene)
    full, labels = _handed(scene, room=0)
    assert not labels and full != with_frames
    assert full.splitlines()[1:] == with_frames.splitlines()[1:]

    def broken(_: ProducedItem) -> list[dict[str, Any]]:
        raise OSError("ffmpeg failed")

    monkeypatch.setattr(see, "frames", broken)
    assert _handed(scene) == (full, [])


def test_a_scene_with_no_filmed_clip_gets_nothing(scene: Scene) -> None:
    assert cut_or_refilm.shot(scene) is None
    assert cut_or_refilm.hand_over(scene, None, room=25) == ("", [])


def test_the_room_is_shared_by_the_calls_of_one_turn(scene: Scene) -> None:
    session = scene.job.session
    assert session is not None

    def called(number: int, pictures: int) -> ToolCall:
        return session.tool_calls.create(
            agent="producer",
            tool="file_scene_change",
            call_id=f"call-{number}",
            arguments={},
            pictures=[{"label": "frame", "key": f"{number}-{i}"} for i in range(pictures)],
        )

    called(1, 10)
    ModelCall.objects.create(
        session=session,
        purpose="produce",
        model="gpt",
        handoff={},
        attempt=1,
        outcome=ModelCall.Outcome.SUCCEEDED,
        duration_ms=1,
    )
    called(2, 15)
    third = called(3, 0)

    assert cut_or_refilm.room_left(third) == picture_budget.MOST_SEE_PICTURES - 15


def test_an_owner_asked_new_take_of_a_filmed_shot_is_refused_a_blank_reason(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clip(scene, monkeypatch, 3)
    blank = cut_or_refilm.REASON_BLANK.format(scene=2)
    with pytest.raises(Refused) as filed:
        cut_or_refilm.require_reason(scene, None, AskedChangeFiling(), " ")
    assert str(filed.value) == blank
    opened = SceneAgentRun(asked_filing_id=1)
    with pytest.raises(Refused) as running:
        cut_or_refilm.require_reason(scene, opened, None, "")
    assert str(running.value) == blank
    cut_or_refilm.require_reason(scene, opened, None, "from 0.2 to 1.9 s; mid-shot")


def test_the_reason_is_not_asked_on_any_other_filming(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_or_refilm.require_reason(scene, None, AskedChangeFiling(), "")
    _clip(scene, monkeypatch, 3)
    cut_or_refilm.require_reason(scene, None, None, "")
    cut_or_refilm.require_reason(scene, SceneAgentRun(), None, "")


@pytest.mark.parametrize(
    ("data", "form_version", "saved_before"),
    [
        ({}, CUT_CANT_FIX_FORM_VERSION - 1, True),
        ({}, CUT_CANT_FIX_FORM_VERSION, False),
        ({"cut_cant_fix": ""}, CUT_CANT_FIX_FORM_VERSION - 1, False),
    ],
)
def test_a_film_call_saved_before_the_box_is_not_refused_after_a_restart(
    data: dict[str, Any], form_version: int, saved_before: bool
) -> None:
    arguments = {"scene": 2, "description": "She lifts the mug.", "sounds": "", **data}
    tool = FilmScene.model_validate(
        arguments, context={"restarted": True, "form_version": form_version}
    )
    assert tool._saved_before_cut_cant_fix is saved_before
