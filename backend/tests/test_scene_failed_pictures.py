"""Picture findings reach the Producer before a film starts and remain in its record."""

from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel
from jobs.models import ProducedItem, Scene, SceneAgentRun
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import HeldSteps, handoffs, paid_for, recorded, results_of
from .test_free_scene_plan import free_scene
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_end_pictures import end_picture
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)
FLOATS = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The object floats."}}
NO_LABEL = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The label is gone."}}
BROLL, TALKING = 2, 3


@pytest.mark.parametrize("scene", [BROLL, TALKING], ids=["broll", "talking"])
@pytest.mark.parametrize("frame", ["starting", "end"])
def test_a_failed_picture_can_be_filmed_with_its_saved_developer_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    scene: int,
    frame: str,
) -> None:
    if frame == "starting":
        fake_model.respond("check_scene_picture", FLOATS)
    else:
        fake_model.respond("check_scene_picture", PICTURE_PASSES, NO_LABEL)
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=scene).line})
    calling(fake_model, say, draw(scene))
    run(fake_model, steps)
    if frame == "end":
        calling(fake_model, say, end_picture(scene=scene))
        run(fake_model, steps)
    finding = "The object floats." if frame == "starting" else "The label is gone."
    assert finding in recent_results(fake_model)[-1].text
    picture = ProducedItem.objects.get(kind=f"{frame}_picture", scene__number=scene)
    frame_pick = (
        {"picture": picture.pk}
        if frame == "starting"
        else {"end_picture": picture.pk, "end_picture_reason": "Match the finished result."}
    )
    calling(fake_model, say, film(scene, **frame_pick))
    run(fake_model, steps)

    [request] = handoffs("make_broll_clip")
    assert request[f"{frame}_picture"] == picture.file
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP, scene__number=scene).exists()
    [notice] = [
        warning["text"]
        for warning in api.get(f"/api/sessions/{session_id}/warnings/").json()
        if warning["kind"] == f"failed_{frame}_picture_filmed"
    ]
    assert f"Scene {scene}" in notice and f"{frame} picture {picture.pk}" in notice
    assert ("problem", notice) in recorded(api, session_id)
    assert not any(
        message["text"] == notice
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
    )


def test_another_scenes_picture_with_a_different_cast_cannot_be_filmed(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    calling(fake_model, say, draw(TALKING))
    run(fake_model, steps)
    picture = ProducedItem.objects.get(
        kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=TALKING
    )
    calling(fake_model, say, film(BROLL, picture=picture.pk))

    assert "doesn't show scene 2's saved cast" in results_of("film")[0]
    assert not steps.held
    assert "make_broll_clip" not in paid_for()


def test_changing_the_action_does_not_reset_picture_tries(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES, PICTURE_PASSES)
    calling(fake_model, say, draw(BROLL))
    run(fake_model, steps)
    calling(fake_model, say, end_picture(scene=BROLL))
    run(fake_model, steps)
    saved = SceneAgentRun.objects.get(agent_fix__step__scene__number=BROLL)
    SceneAgentRun.objects.filter(pk=saved.pk).update(starting_pictures=6, end_pictures=6)
    scene = Scene.objects.get(number=BROLL)
    changed = free_scene(
        shows="The mug is lifted from the counter.",
        line=scene.line,
        speaker=EARLIER_PRESENTER,
        seconds=scene.seconds,
    )

    calling(fake_model, say, ("edit_scene", {"scene": BROLL, "scene_plan": changed}))
    calling(fake_model, say, draw(BROLL), end_picture(scene=BROLL))

    scene.refresh_from_db()
    assert scene.shows == changed["shows"]
    assert "All 6 starting-picture tries" in results_of("draw_scene_picture")[-1]
    assert "starting picture is out of date" in results_of("make_end_picture")[-1]
    saved.refresh_from_db()
    assert (saved.starting_pictures, saved.end_pictures) == (6, 6)
    assert paid_for().count("draw_scene_picture") == 1
    assert paid_for().count("make_end_picture") == 1
    assert not steps.held
