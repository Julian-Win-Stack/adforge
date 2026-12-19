import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.scene_agent import product_flags
from chat.models import Session
from jobs import draw_around, notices, plan_edits
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep

from .conftest import recorded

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
    session = scene.job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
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


def test_only_drawn_edited_and_pasted_product_flags_count(
    scene: Scene, api: APIClient, session_id: str
) -> None:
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
    assert len(recorded(api, session_id, kind=notices.FIRST_PRODUCT_FLAG.name)) == 1


def test_only_an_edit_that_changes_the_shot_resets_the_count(
    scene: Scene, api: APIClient, session_id: str
) -> None:
    first = _picture(scene, 1)
    assert product_flags.told(first)
    ToolCall.objects.create(
        session_id=session_id,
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
    assert len(recorded(api, session_id, kind=notices.FIRST_PRODUCT_FLAG.name)) == 2


def test_a_legacy_edit_does_not_reset_another_shot_that_takes_its_number(
    scene: Scene, session_id: str
) -> None:
    first = _picture(scene, 1)
    other = scene.job.scenes.create(number=2, kind=Scene.Kind.SILENT)
    ToolCall.objects.create(
        session_id=session_id,
        job=scene.job,
        agent="producer",
        tool="edit_scene",
        call_id="legacy-edit",
        arguments={"scene": 2, "scene_plan": {"shows": "The back of the product."}},
        answer="made",
        result="Changed the plan: scene 2's shows.",
        finished_at=timezone.now(),
    )
    plan_edits.renumber(scene.job, [other, scene])
    scene.refresh_from_db()
    assert scene.number == 2
    following = _picture(scene, 2)

    assert product_flags.flagged(scene) == [first, following]
    assert not product_flags.told(following)


def test_only_work_started_under_the_current_shot_plan_counts(scene: Scene) -> None:
    old = _picture(scene, 1)
    scene.last_shot_edit_at = timezone.now()
    scene.save(update_fields=["last_shot_edit_at"])
    delayed = _picture(scene, 2)
    assert old.step is not None and delayed.step is not None
    SceneStep.objects.filter(pk=delayed.step.pk).update(started_at=old.step.started_at)
    delayed.refresh_from_db()
    assert not product_flags.flagged(scene)
    assert not product_flags.told(delayed)

    redo = _picture(scene, 3)
    redo.step = old.step
    redo.sent = {"redrawn_from": old.pk, "product_flag_started_at": timezone.now().isoformat()}
    redo.save(update_fields=["sent", "step"])

    assert product_flags.flagged(scene) == [redo]
    assert product_flags.told(redo).strip() == product_flags.FIRST_FLAG_FACT


def test_a_held_plan_fingerprint_does_not_include_the_flag_reset_timestamp(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as before_deploy:
        before_deploy.setattr(
            Scene._meta,
            "concrete_fields",
            [field for field in Scene._meta.concrete_fields if field.name != "last_shot_edit_at"],
        )
        held_plan = scene.plan_print()

    scene.last_shot_edit_at = timezone.now()
    assert scene.plan_print() == held_plan
