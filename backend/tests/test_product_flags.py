from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents import look_check, reusable_media
from agents.loop import Tool, ToolAnswer
from agents.loop import _run as run_tool
from agents.models import ToolCall
from agents.one_agent_filming import FilmScene
from agents.one_agent_pictures import EditScenePicture
from agents.one_agent_scenes import DrawScenePicture
from agents.producer import PRODUCER
from agents.product_shots import SHOT_TOOL, DrawProductShots
from agents.scene_agent import product_flags
from chat.models import Session
from jobs import draw_around, notices, plan_edits
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep

from .conftest import recorded
from .test_planned_real_pictures import add_picture
from .test_same_starting_picture import _file_change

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
    assert product_flags.told(drawn).strip() == product_flags.SECOND_FLAG_FACT.format(count=2)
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
    assert product_flags.told(following).strip() == product_flags.SECOND_FLAG_FACT.format(count=2)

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
    assert product_flags.told(following).strip() == product_flags.SECOND_FLAG_FACT.format(count=2)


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


def _run(
    scene: Scene, tool: type[Tool], arguments: dict[str, Any], *, saved: bool = False
) -> ToolAnswer:
    session = scene.job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=scene.job,
        agent="producer",
        tool=tool.name,
        call_id=f"next-{scene.job.tool_calls.count()}",
        arguments=arguments if tool is DrawProductShots else {"scene": scene.number, **arguments},
        form_version=1 if saved else tool.form_version,
    )
    return run_tool(PRODUCER, call, tool, restarted=saved)


def test_the_second_flag_tells_the_producer_and_the_next_drawing_is_refused(
    scene: Scene, api: APIClient, session_id: str
) -> None:
    _picture(scene, 1)
    second = _picture(scene, 2)
    assert product_flags.SECOND_FLAG_FACT.format(count=2) in product_flags.told(second)
    answer = _run(
        scene,
        DrawScenePicture,
        {
            "real_size": "Mug",
            "product_words": "none in view",
            "description": "A mug",
            "one_step_because": "No hand touches it",
        },
    )
    assert answer.kind == "cant"
    assert product_flags.REFUSAL.format(count=2) in answer.text
    assert len(recorded(api, session_id, kind=notices.THIRD_PRODUCT_DRAWING_REFUSED.name)) == 1
    assert not scene.job.model_calls.exists()
    assert scene.steps.count() == 2


def test_the_limit_also_refuses_edits_and_product_shot_drawings(scene: Scene) -> None:
    _picture(scene, 1)
    _picture(scene, 2)
    edit = _run(scene, EditScenePicture, {"change": "Show the handle", "keep": ["Light"]})
    batch = _run(
        scene,
        DrawProductShots,
        {
            "people_place_light": "A table in daylight",
            "shots": [
                {
                    "scene": scene.number,
                    "description": "Mug",
                    "on_product": "nothing",
                    "real_size": "A mug",
                    "product_words": "none in view",
                    "photo_this_way": None,
                }
            ],
        },
    )
    for outcome in (edit, batch):
        assert outcome.kind == "cant"
        assert product_flags.REFUSAL.format(count=2) in outcome.text
    assert scene.steps.count() == 2


@pytest.mark.parametrize("use_batch", [False, True], ids=["one scene", "product shots"])
def test_a_keepable_plan_photo_does_not_reopen_drawing_after_the_second_flag(
    scene: Scene, use_batch: bool
) -> None:
    _picture(scene, 1)
    _picture(scene, 2)
    add_picture(scene)
    scene.on_screen = "product"
    scene.product_motion = "still"
    scene.photo_this_way = "1"
    scene.save(update_fields=["on_screen", "product_motion", "photo_this_way"])

    shot = {
        "real_size": "Mug",
        "product_words": "none in view",
        "description": "A wider view",
    }
    if use_batch:
        answer = _run(
            scene,
            DrawProductShots,
            {
                "people_place_light": "A table in daylight",
                "shots": [
                    {**shot, "scene": scene.number, "on_product": "nothing", "photo_this_way": None}
                ],
            },
        )
    else:
        answer = _run(scene, DrawScenePicture, {**shot, "one_step_because": "Use the real picture"})
    # Both tools draw new; keeping the picture and drawing around it is use_shop_photo's.
    assert answer.kind == "cant", answer.text
    assert product_flags.REFUSAL.format(count=2) in answer.text
    assert "use_shop_photo with crop, extend or draw_around" in answer.text


@pytest.mark.parametrize(
    ("proof", "saved", "passing"),
    [
        ("", False, False),
        ("Any written line", False, False),
        ("", True, False),
        ("", False, True),
    ],
)
def test_filming_asks_for_a_written_line_only_for_a_flagged_picture(
    scene: Scene,
    api: APIClient,
    session_id: str,
    proof: str,
    saved: bool,
    passing: bool,
) -> None:
    _picture(scene, 1)
    current = _picture(scene, 2)
    if passing:
        current = _picture(scene, 3)
        current.ruling = {"status": "passed", "answers": {"product_same": {"passes": True}}}
        current.save(update_fields=["ruling"])
    args = {"description": "Still camera", "sounds": "Room tone", "picture": current.pk}
    if not saved:
        args["check_wrong_proof"] = proof
    answer = _run(scene, FilmScene, args, saved=saved)
    if not proof and not saved and not passing:
        assert answer.kind == "cant"
        assert product_flags.PROOF_BLANK.format(picture=current.pk, count=2) in answer.text
        assert len(recorded(api, session_id, kind=notices.FLAGGED_PICTURE_PROOF_BLANK.name)) == 1
    else:
        assert answer.kind == "made", answer.text
    assert bool(
        recorded(api, session_id, kind=notices.FLAGGED_PICTURE_FILMED_WITH_PROOF.name)
    ) == bool(proof)


@pytest.mark.usefixtures("fake_model")
@pytest.mark.parametrize(
    ("fix", "origin"),
    [
        (look_check.PRODUCT_ONLY, "draw_scene_picture"),
        (look_check.WHOLE, "draw_scene_picture"),
        (look_check.WHOLE, SHOT_TOOL),
    ],
)
def test_owner_look_check_stops_a_third_drawing_and_records_it(
    scene: Scene,
    api: APIClient,
    session_id: str,
    fix: str,
    origin: str,
) -> None:
    _picture(scene, 1)
    current = _picture(scene, 2, tool=origin)
    assert current.step is not None
    earlier = current.step.tool_call
    shot = {
        "scene": scene.number,
        "description": "Mug",
        "real_size": "Cup",
        "product_words": "none in view",
    }
    earlier.arguments = (
        {
            **shot,
            "wide": {"shots": [shot], "cast": [], "people_place_light": "A table in daylight"},
            "index": 0,
        }
        if origin == SHOT_TOOL
        else shot
    )
    earlier.save(update_fields=["arguments"])
    filing = _file_change(scene)
    filing.product_looks_wrong = True
    filing.save(update_fields=["product_looks_wrong"])

    answer = _run(
        scene,
        look_check.CheckProductLook,
        {
            "fix": fix,
            "look_line": "right",
            "picture_change": "Show the handle",
        },
    )

    assert product_flags.REFUSAL.format(count=2) in answer.text
    assert len(recorded(api, session_id, kind=notices.THIRD_PRODUCT_DRAWING_REFUSED.name)) == 1
    assert not scene.job.model_calls.exists()
    assert scene.steps.count() == 2
    filing.refresh_from_db()
    if filing.look_checked is None:
        clarified = _run(
            scene,
            look_check.CheckProductLook,
            {
                "fix": look_check.SELF,
                "look_line": "right",
                "picture_change": "Show the handle",
            },
        )
        assert clarified.kind == "made", clarified.text
        filing.refresh_from_db()
        assert filing.look_checked is not None


def test_an_adopted_picture_does_not_count_but_still_needs_proof_after_two_real_flags(
    scene: Scene,
    session_id: str,
) -> None:
    first = _picture(scene, 1)
    adopt = ToolCall.objects.create(
        session_id=session_id,
        job=scene.job,
        agent="producer",
        tool="film",
        call_id="adopt",
        arguments={},
    )
    copy = reusable_media.use_picture(adopt, scene, first)
    assert product_flags.flagged(scene) == [first]
    assert not product_flags.told(copy)

    second = _picture(scene, copy.version + 1)
    assert product_flags.flagged(scene) == [first, second]
    answer = _run(
        scene,
        FilmScene,
        {
            "description": "Still camera",
            "sounds": "Room tone",
            "picture": copy.pk,
        },
    )
    assert answer.kind == "cant"
    assert product_flags.PROOF_BLANK.format(picture=copy.pk, count=2) in answer.text
