"""A failed scene remains in the approved plan until the Producer changes it."""

from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from agents.models import SystemNote
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs import notices
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .archived_cards import saved_run
from .conftest import HeldSteps, handoffs, recorded, results_of
from .scene_script import make_scene_clip
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)
REASON = "The mug handle drifts out of view."
ALTERNATIVE = "Try a detail view from further to the right."


def give_up(scene: int) -> tuple[str, dict[str, str | int]]:
    return "give_up", {"scene": scene, "reason": REASON, "alternative": ALTERNATIVE}


def test_a_failed_scene_stays_in_the_plan_and_blocks_assembly(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    saved = Scene.objects.get(number=2)
    calling(fake_model, say, draw(2))
    steps.run_held()

    calling(fake_model, say, give_up(2), ("assemble_ad", {}))

    scene = Scene.objects.get(number=2)
    assert (scene.pk, scene.kind, scene.line, scene.shows) == (
        saved.pk,
        saved.kind,
        saved.line,
        saved.shows,
    )
    assert not Job.objects.get().produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()
    assert REASON in results_of("give_up")[-1]
    card = next(
        row for row in api.get(f"/api/sessions/{session_id}/scenes/").json() if row["scene"] == 2
    )
    assert card["gave_up"]["reason"] == REASON
    refusal = results_of("assemble_ad")[-1].lower()
    assert "0 of 3 planned scenes" in refusal and "scene 2 has 4 tries left" in refusal


@pytest.mark.parametrize("has_clip", [False, True], ids=["planned", "previously-filmed"])
def test_a_failed_film_preserves_the_owners_overlay_and_earlier_clip(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    has_clip: bool,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    if has_clip:
        make_scene_clip(fake_model, steps, say)
    else:
        calling(fake_model, say, draw(2))
        steps.run_held()

    saved = Scene.objects.get(number=2)
    earlier = list(saved.produced.filter(kind=ProducedItem.Kind.CLIP).values_list("pk", flat=True))

    def fail_after_change() -> dict[str, object]:
        calling(fake_model, say, ("edit_scene", {"scene": 2, "overlay": "Dishwasher safe"}))
        raise ClipFailed("The video service stopped.")

    fake_model.respond("make_clip", fail_after_change)
    calling(fake_model, say, film(2))
    steps.run_held()

    scene = Scene.objects.get(pk=saved.pk)
    assert scene.shows == saved.shows
    assert scene.overlay == "Dishwasher safe"
    assert (
        list(scene.produced.filter(kind=ProducedItem.Kind.CLIP).values_list("pk", flat=True))
        == earlier
    )
    assert "The video service stopped" in str(handoffs("produce")[-1])


def test_assembly_applies_the_filmed_scene_floor_even_while_another_scene_is_filming(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    make_scene_clip(fake_model, steps, say, scene=1)
    calling(fake_model, say, draw(2), draw(3))
    steps.run_held()
    calling(fake_model, say, give_up(2), film(3), ("assemble_ad", {}))

    (refusal,) = results_of("assemble_ad")
    assert "1 of 3 planned scenes" in refusal
    assert "Scene 2 has 4 tries left" in refusal and "Scene 3 has 4 tries left" in refusal
    assert recorded(api, session_id, kind=notices.TOO_FEW_FILMED_SCENES.name)


def test_a_historical_failed_scene_keeps_its_record_without_reliving_recovery(
    scene_agent_ready: None,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
) -> None:
    step, _ = saved_run(Scene.objects.get(number=2))
    directive = (
        " Give this scene one different idea through pass_note, owner_asked false; "
        "after its one extra run, finish with the clip or the automatic talking recovery."
    )
    step.result = f"Background step finished: scene 2's agent gave up: {REASON}{directive}"
    step.save(update_fields=["result"])

    fake_model.respond("produce", turn(says="We can decide what works for the ad."))
    say("What happened to scene 2?")

    reread = str(handoffs("produce")[-1]["conversation"])
    assert REASON in reread
    assert "automatic talking recovery" not in reread
    assert directive in SceneStep.objects.get(pk=step.pk).result
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()
