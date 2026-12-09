"""The Producer is shown one frame a second of a new clip, and of the finished ad; its closer
look at a clip and the clip judge keep five a second."""

from typing import Any

import pytest
from pytest_django import Settings

from agents.scene_agent.lifecycle import NEW_CLIP_FRAMES_LINE
from agents.scene_agent.media import new_clip_frames
from gateway.fake import FakeModel, turn
from jobs.models import ProducedItem, SceneStep

from .conftest import ScriptedProducer, given_to_the_producer, handoffs, producer_turns
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _times(label: str) -> list[float]:
    """The frame times a picture's label names."""
    _, _, times = label.partition(" at ")
    return [float(each.removesuffix(" s")) for each in times.split(", ") if each.endswith(" s")]


def _see_clip() -> tuple[str, dict[str, Any]]:
    return "see", {"what": "clip", "ad": 1, "scene": 1, "number": None}


@pytest.mark.parametrize("checked", [True, False], ids=["judged", "never judged"])
def test_a_filmed_clip_is_told_one_frame_a_second_and_see_shows_five(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    checked: bool,
) -> None:
    # Judged, the frames are taken from the judge's; never judged, they are cut from the clip.
    settings.QUALITY_CHECKS = checked
    write_through_chat(producer, fake_model, product_page_url, free_plan(free_scene(seconds=5)))
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told("Draw the scene.", draw(), turn())
    producer.steps.run_held()
    producer.told("Film the scene.", film(seconds=5), turn())
    producer.steps.run_held()

    step = SceneStep.objects.get(kind=SceneStep.Kind.FILM_SCENE)
    assert step.status == SceneStep.Status.FINISHED, step.reason
    labels = [each["label"] for each in step.pictures if ", new clip, " in each["label"]]
    assert labels and all(label.startswith("Try 1, new clip, Frame") for label in labels)
    assert [time for label in labels for time in _times(label)] == [0, 1, 2, 3, 4]
    assert len(labels) == 2  # four to a picture
    assert NEW_CLIP_FRAMES_LINE in step.result

    # The clip judge was shown its own frames, five a second, as before.
    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP)
    kept = ((clip.ruling or {}).get("pictures") or {}).get("frames")
    assert bool(kept) == bool(handoffs("check_clip_product")) == checked
    five = [round(index / 5, 2) for index in range(25)]
    if kept:
        assert [time for each in kept for time in each["times"]] == five
    # Cut again, as when the note is made again, the frames keep their keys.
    again = [each.key for each in new_clip_frames(clip, "Try 1, new clip")]
    assert again == [each["key"] for each in step.pictures if ", new clip, " in each["label"]]

    # The closer look still shows five frames a second, in today's words.
    producer.told("Look closer at the clip.", _see_clip(), "I looked closer.")
    [answer] = [
        each for each in given_to_the_producer(producer_turns()) if each.get("tool") == "see"
    ]
    shown = [time for each in answer["pictures"] for time in _times(each["label"])]
    assert shown == five
    assert "5 a second" in answer["result"]
