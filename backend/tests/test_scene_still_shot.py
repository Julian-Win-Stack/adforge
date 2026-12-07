"""A small camera move pins the start and crop that the Producer previewed."""

import io
from collections.abc import Callable
from typing import Any

import PIL.Image
import pytest

from adforge import file_store
from agents.loop import SHOWN_EARLIER
from agents.models import ToolCall
from agents.scene_prompts import PINNED_CAMERA_PACE, PULL_BACK, PUSH_IN, StillShot
from gateway.fake import FakeModel
from gateway.types import ClipFailed, Shown, ToolUse
from jobs import notices
from jobs.models import Job, ProducedItem, Scene
from jobs.notices import warnings_for_ad

from .conftest import HeldSteps, handoffs, paid_for, picture, results_of
from .legacy_ads import archived_broll_checked  # noqa: F401
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_end_pictures import end_picture
from .test_scene_pictures import PICTURE_PASSES, picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def _opened(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return opened.convert("RGB")


def close_frame(
    fake_model: FakeModel, say: Callable[..., None], scene: int, *, x: int = 30
) -> tuple[int, str]:
    calling(
        fake_model,
        say,
        ("show_close_frame", {"scene": scene, "crop_x": x, "crop_y": 60, "closeness": 2}),
    )
    conversation = fake_model.turns_taken[-1].handoff.conversation
    shown = next(
        item
        for item in reversed(conversation)
        if isinstance(item, ToolUse) and item.tool == "show_close_frame"
    )
    number = int(shown.result.split()[2])
    whole, crop = [Shown(**picture) for picture in ToolCall.objects.get(pk=number).pictures]
    earlier_pictures = {
        picture.key
        for item in conversation[: conversation.index(shown)]
        for picture in item.pictures
    }
    if whole.key in earlier_pictures:
        assert shown.pictures == [crop]
        assert f"{whole.label} {SHOWN_EARLIER}" in shown.result
    else:
        assert shown.pictures == [whole, crop]
    assert crop.key != whole.key
    return number, crop.key


def test_a_close_preview_reports_native_width_and_warns_before_stretching(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).update(
        file=file_store.save("drawn-frame.png", picture(1152, 2048, (60, 80, 90)))
    )

    close_frame(fake_model, say, 2)
    stretched = results_of("show_close_frame")[-1]
    calling(fake_model, say, ("show_close_frame", {"scene": 2, "closeness": 1.5}))
    sharp = results_of("show_close_frame")[-1]

    assert "576 real pixels" in stretched and "768 pixels wide" in stretched
    assert "stretch" in stretched and "small print" in stretched and "1.5 times closer" in stretched
    assert "768 real pixels" in sharp and "stretch" not in sharp
    assert not handoffs("make_broll_clip")


@pytest.mark.parametrize("direction", [PULL_BACK, PUSH_IN])
@pytest.mark.parametrize("scene", [2, 3], ids=["voice-over", "speaking"])
def test_a_still_shot_uses_the_previewed_crop_and_its_starting_picture(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    direction: StillShot,
    scene: int,
) -> None:
    calling(fake_model, say, draw(scene))
    run(fake_model, steps)
    number, cropped = close_frame(fake_model, say, scene)
    start = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE).file
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=scene).line})
    description = "The camera moves steadily while the mug stays in the same place."
    calling(
        fake_model, say, film(scene, move=direction, close_frame=number, description=description)
    )
    run(fake_model, steps)

    [sent] = handoffs("make_broll_clip")
    assert description in sent["prompt"]
    assert PINNED_CAMERA_PACE in sent["prompt"]
    assert (sent["starting_picture"], sent["end_picture"]) == (
        (cropped, start) if direction == PULL_BACK else (start, cropped)
    )
    assert cropped != start
    assert _opened(cropped).size == _opened(start).size


def test_an_unused_failed_end_picture_does_not_hold_back_a_camera_move(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    failed = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The label is gone."}}
    fake_model.respond("check_scene_picture", PICTURE_PASSES, failed)
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, end_picture(2))
    run(fake_model, steps)
    number, cropped = close_frame(fake_model, say, 2)
    calling(fake_model, say, film(2, move=PUSH_IN, close_frame=number))
    run(fake_model, steps)

    [sent] = handoffs("make_broll_clip")
    unused_end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    assert (unused_end.ruling or {})["status"] == "failed"
    assert sent["end_picture"] == cropped and cropped != unused_end.file
    assert not [
        warning
        for warning in warnings_for_ad(Job.objects.get())
        if warning["kind"] == notices.FAILED_END_PICTURE_FILMED.name
    ]


def test_an_ordinary_action_does_not_pin_a_last_frame(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    description = "A hand turns the mug to show its handle."
    calling(fake_model, say, film(2, description=description))
    run(fake_model, steps)

    [sent] = handoffs("make_broll_clip")
    assert description in sent["prompt"]
    assert PINNED_CAMERA_PACE not in sent["prompt"]
    assert sent.get("end_picture") is None


def test_a_camera_move_uses_the_new_preview_when_retrying_a_saved_scene(
    fake_model: FakeModel,
    archived_broll_checked: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2, seconds=6, move=PUSH_IN))
    assert "Use show_close_frame" in results_of("film")[-1]
    assert "make_broll_clip" not in paid_for()

    fake_model.respond("make_clip", ClipFailed("The render did not finish."), {})
    chosen = [close_frame(fake_model, say, 2, x=x) for x in (30, 60)]
    for number, _ in chosen:
        calling(fake_model, say, film(2, seconds=6, move=PUSH_IN, close_frame=number))
        run(fake_model, steps)

    sent: list[dict[str, Any]] = handoffs("make_broll_clip")
    assert [request["end_picture"] for request in sent] == [cropped for _, cropped in chosen]
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP).count() == 1


def test_a_pinned_move_refuses_an_edited_end_picture_even_with_a_crop(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, end_picture(2))
    run(fake_model, steps)
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    number, _ = close_frame(fake_model, say, 2)

    calling(fake_model, say, film(2, move=PUSH_IN, close_frame=number, end_picture=end.pk))

    assert "one at a time" in results_of("film")[-1]
    assert not handoffs("make_broll_clip")
