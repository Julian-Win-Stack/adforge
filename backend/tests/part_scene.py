"""Direct Producer tools for scenes that use an owner part."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel
from jobs.models import Scene
from jobs.pace import h3_clip_seconds

from .conftest import HeldSteps, results_of
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, run
from .test_scene_pictures import PICTURE_PASSES


@pytest.fixture(autouse=True)
def part_picture_checks(fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def draw_part_scene(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    *,
    scene: int = 2,
    item: int | None = None,
) -> None:
    picks = [] if item is None else [{"library_item": item, "take": "Use the part's shape."}]
    calling(fake_model, say, draw(scene, picks=picks))
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    run(fake_model, steps)


def film_part_scene(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    *,
    scene: int = 2,
) -> None:
    row = Scene.objects.get(number=scene)
    # The saved plans sometimes predate stored lengths.
    seconds = h3_clip_seconds(len(row.line.split()))
    if row.line:
        fake_model.respond("transcribe_line", {"text": row.line})
    calling(fake_model, say, film(scene, seconds=seconds))
    assert results_of("film")[-1].startswith("Started"), results_of("film")[-1]
    run(fake_model, steps)
    attempt = row.produced.filter(kind="clip").latest("pk").agent_try.number
    calling(fake_model, say, keep(scene, **{"try": attempt}))
    assert results_of("keep_clip")[-1].startswith("Kept")
