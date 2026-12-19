from collections.abc import Iterator
from typing import Any

import pytest
from django.utils import timezone

from agents.models import ToolCall
from agents.scene_agent import product_flags
from chat.models import Session
from jobs import draw_around, notices
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene(session_id: str) -> Scene:
    session = Session.objects.get(pk=session_id)
    product = Product.objects.create(session=session, product_name="Mug")
    job = Job.objects.create(session=session, product=product)
    return job.scenes.create(number=1, kind=Scene.Kind.SILENT)


def _picture(
    scene: Scene,
    version: int,
    *,
    tool: str = "draw_scene_picture",
    how: str = "",
    pasted: bool = False,
    question: str = "product_same",
) -> ProducedItem:
    call = ToolCall.objects.create(
        session=scene.job.session,
        job=scene.job,
        agent="producer",
        tool=tool,
        call_id=f"picture-{version}",
        arguments={"real_product_in_scene": pasted},
    )
    step = scene.steps.create(
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE, status=SceneStep.Status.FINISHED, tool_call=call
    )
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        step=step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file=f"picture-{version}.png",
        version=version,
        ruling={"status": "failed", "answers": {question: {"passes": False}}},
        sent={"form": {"how": how}},
    )


def _notices(scene: Scene) -> Iterator[dict[str, Any]]:
    scene.job.refresh_from_db()
    return (
        warning
        for warning in scene.job.ad_warnings
        if warning["kind"] == notices.FIRST_PRODUCT_FLAG.name
    )


def test_only_drawn_edited_and_pasted_product_flags_count(scene: Scene) -> None:
    for version, how in enumerate(("cropped", "extended", draw_around.HOW), 1):
        kept = _picture(scene, version, tool="use_shop_photo", how=how)
        assert not product_flags.told(kept)
    around_by_default = _picture(scene, 4, tool="draw_product_shot", how=draw_around.HOW)
    physics_only = _picture(scene, 5, question="physics")
    readiness_only = _picture(scene, 6, question="product_ready")
    pasted = _picture(scene, 7, tool="use_shop_photo", how="new_place")
    drawn = _picture(scene, 8)
    edited = _picture(scene, 9, tool="edit_scene_picture")
    older_paste = _picture(scene, 10, tool="use_shop_photo", pasted=True)

    for ignored in (around_by_default, physics_only, readiness_only):
        assert not product_flags.told(ignored)
    assert product_flags.flagged(scene) == [pasted, drawn, edited, older_paste]
    assert product_flags.told(pasted).strip() == product_flags.FIRST_FLAG_FACT
    assert product_flags.told(pasted).strip() == product_flags.FIRST_FLAG_FACT
    assert not product_flags.told(drawn)
    assert len(list(_notices(scene))) == 1


def test_only_an_edit_that_changes_the_shot_resets_the_count(scene: Scene) -> None:
    first = _picture(scene, 1)
    assert product_flags.told(first)
    ToolCall.objects.create(
        session=scene.job.session,
        job=scene.job,
        agent="producer",
        tool="edit_scene",
        call_id="unchanged",
        arguments={"scene": 1, "scene_plan": {}},
        answer="made",
        result="The plan already is as asked, so nothing changed.",
        finished_at=timezone.now(),
    )
    following = _picture(scene, 2)
    assert product_flags.flagged(scene) == [first, following]
    assert not product_flags.told(following)

    scene.last_shot_edit_at = timezone.now()
    scene.number = 2
    scene.save(update_fields=["last_shot_edit_at", "number"])
    after_edit = _picture(scene, 3)
    assert product_flags.flagged(scene) == [after_edit]
    assert product_flags.told(after_edit).strip() == product_flags.FIRST_FLAG_FACT
    assert len(list(_notices(scene))) == 2
