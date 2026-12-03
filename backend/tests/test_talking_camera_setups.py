"""Talking shots keep the Producer's camera choices, room and presenter references."""

from collections.abc import Callable
from typing import Any

import pytest

from adforge import file_store
from gateway.fake import FakeModel, turn
from jobs.models import Job, ProducedItem, Scene
from jobs.pace import h3_clip_seconds

from .conftest import HeldSteps, handoffs, results_of
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, checked, run  # noqa: F401 (checked is a fixture)
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

CAMERAS = {
    1: "Handheld selfie, close to her face with a little natural movement.",
    3: "Static phone propped at table height, framing her and the mug from across the table.",
}
ROOM = "A bright kitchen with a wooden table beside a window."


@pytest.fixture
def talking_room(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    say: Callable[..., None],
) -> ProducedItem:
    calling(fake_model, say, ("set_place", {"scene": 1, "new_place": ROOM}))
    return Scene.objects.get(number=1).produced.get(kind=ProducedItem.Kind.SCENE_ROOM)


def test_the_producer_draws_and_films_distinct_talking_camera_setups_in_the_same_room(
    fake_model: FakeModel, talking_room: ProducedItem, steps: HeldSteps, say: Callable[..., None]
) -> None:
    portrait = Job.objects.get().produced.get(kind=ProducedItem.Kind.PORTRAIT)
    picks = [{"picture": talking_room.pk, "take": "Use this room without copying its view."}]
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    calling(
        fake_model,
        say,
        *(draw(number, description=camera, picks=picks) for number, camera in CAMERAS.items()),
    )
    assert all(answer.startswith("Started") for answer in results_of("draw_scene_picture"))
    run(fake_model, steps)

    starts = {
        number: ProducedItem.objects.get(
            kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=number
        )
        for number in CAMERAS
    }
    for (number, camera), sent in zip(CAMERAS.items(), handoffs("draw_scene_picture"), strict=True):
        assert camera in sent["prompt"]
        assert {talking_room.file, portrait.file} <= set(sent["pictures"])
        saved = starts[number].sent
        assert saved is not None
        assert {talking_room.file, portrait.file} <= {item["file"] for item in saved["photos"]}

    scenes = list(Scene.objects.filter(number__in=CAMERAS).order_by("number"))
    fake_model.respond("transcribe_line", *({"text": scene.line} for scene in scenes))
    calling(
        fake_model,
        say,
        *(
            film(
                scene.number,
                picture=starts[scene.number].pk,
                seconds=h3_clip_seconds(len(scene.line.split())),
                description=CAMERAS[scene.number],
            )
            for scene in scenes
        ),
    )
    assert all(answer.startswith("Started filming") for answer in results_of("film"))
    run(fake_model, steps)

    for scene, sent in zip(scenes, fake_model.broll_clips_asked, strict=True):
        filmed = scene.produced.get(kind=ProducedItem.Kind.CLIP)
        assert filmed.picture_id == starts[scene.number].pk
        assert sent["starting_picture"] == file_store.read(starts[scene.number].file)
        assert CAMERAS[scene.number] in sent["prompt"]


def test_the_reference_limit_counts_the_room_and_cast_before_a_draw_is_billed(
    fake_model: FakeModel, talking_room: ProducedItem, steps: HeldSteps, say: Callable[..., None]
) -> None:
    picks: list[dict[str, Any]] = [{"library_item": 1, "take": "Match the mug."}] * 15
    picks.append({"picture": talking_room.pk, "take": "Use this room."})
    calling(fake_model, say, draw(1, description=CAMERAS[1], picks=picks))

    [answer] = results_of("draw_scene_picture")
    assert "at most 16 reference photos" in answer and "cast portraits and place" in answer
    assert not steps.held and not handoffs("draw_scene_picture")


def test_the_producer_can_draw_a_talking_shot_using_the_edited_room(
    fake_model: FakeModel, talking_room: ProducedItem, steps: HeldSteps, say: Callable[..., None]
) -> None:
    calling(fake_model, say, ("set_place", {"scene": 1, "edit": "Make the light brighter."}))
    scene = Scene.objects.get(number=1)
    edited = scene.produced.get(kind=ProducedItem.Kind.SCENE_ROOM, version=2)
    assert edited.made_from == talking_room
    fake_model.respond("check_scene_picture", PICTURE_PASSES)

    calling(
        fake_model,
        say,
        draw(1, description=CAMERAS[1], picks=[{"picture": edited.pk, "take": "Use this room."}]),
    )
    run(fake_model, steps)

    sent = handoffs("draw_scene_picture")[-1]
    assert edited.file in sent["pictures"]
    assert talking_room.file not in sent["pictures"]
    assert Job.objects.get().produced.get(kind=ProducedItem.Kind.PORTRAIT).file in sent["pictures"]
