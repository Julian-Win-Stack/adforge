"""Scene edits and filming refuse overlength speech before new model charges."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel
from jobs.models import ProducedItem, Scene
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import HeldSteps, paid_for, results_of
from .test_free_scene_plan import free_scene
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, run
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)
LONG = " ".join(["word"] * 40)


@pytest.mark.parametrize("visible", [False, True], ids=["voice-over", "speaking"])
def test_an_overlength_replacement_is_refused_before_fact_checking(
    scene_agent_ready: None,  # noqa: F811
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    visible: bool,
) -> None:
    scene = Scene.objects.get(number=2)
    original = (scene.kind, scene.line, scene.shows)
    replacement = free_scene(
        shows=scene.shows,
        seconds=15,
        line=LONG,
        people=[EARLIER_PRESENTER] if visible else [],
        speaker=EARLIER_PRESENTER,
    )
    before = paid_for()
    calling(fake_model, say, ("edit_scene", {"scene": 2, "scene_plan": replacement}))

    assert "takes more than 14 seconds" in results_of("edit_scene")[-1]
    scene.refresh_from_db()
    assert (scene.kind, scene.line, scene.shows) == original
    assert paid_for() == before and not steps.held


def test_an_overlength_checkpoint_cannot_buy_a_new_clip(
    scene_agent_ready: None,  # noqa: F811
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    # Before the current line limit, an existing scene could save longer speech.
    Scene.objects.filter(number=2).update(line=LONG)
    calling(fake_model, say, film(2, seconds=15))

    assert "takes more than 14 seconds" in results_of("film")[-1]
    assert not steps.held
    assert "make_broll_clip" not in paid_for()
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP).exists()
