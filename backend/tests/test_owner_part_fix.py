"""The named part path of the owner's product look check."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents import fix_steps, look_check
from agents.loop import ToolAnswer
from agents.loop import _run as run_tool
from agents.models import ToolCall
from agents.producer import PRODUCER
from agents.scene_agent import part_fix, product_flags
from agents.scene_agent.photos import ONE_PHOTO_LINE, one_photo
from chat.models import Attachment, Session
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import notices, part_photos, product_look
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep
from jobs.picture_rules import split_picture_answer

from .conftest import handoffs, picture, recorded
from .test_clothes_ad_boxes import CLOTHES_PLAN
from .test_part_fix import measurements
from .test_planned_real_pictures import add_picture
from .test_product_flags import _picture
from .test_same_starting_picture import _file_change
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene(session_id: str) -> Scene:
    session = Session.objects.get(pk=session_id)
    job = Job.objects.create(session=session, product=Product.objects.create(session=session))
    scene = job.scenes.create(number=1, kind=Scene.Kind.SILENT)
    draw = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="draw_scene_picture",
        call_id="old-draw",
        arguments={},
    )
    step = scene.steps.create(
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        status=SceneStep.Status.FINISHED,
        tool_call=draw,
    )
    ProducedItem.objects.create(
        job=job,
        scene=scene,
        step=step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file=file_store.save("start.png", picture(1152, 2048, (0, 70, 90))),
        version=1,
        ruling={"status": "passed", "answers": None},
    )
    filing = _file_change(scene)
    filing.product_looks_wrong = True
    filing.save(update_fields=["product_looks_wrong"])
    return scene


def _part_call(scene: Scene, **values: Any) -> ToolCall:
    session = scene.job.session
    assert session is not None
    return ToolCall.objects.create(
        session=session,
        job=scene.job,
        agent=PRODUCER.name,
        tool=look_check.CheckProductLook.name,
        call_id="check-part",
        arguments={
            "scene": scene.number,
            "look_line": "right",
            "fix": look_check.PART_ONLY,
            "part": "second handle",
            "what": "only the original handle",
            **values,
        },
    )


def _check(scene: Scene, **values: Any) -> ToolAnswer:
    return run_tool(
        PRODUCER, _part_call(scene, **values), look_check.CheckProductLook, restarted=False
    )


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("part", look_check.PART_BLANK),
        ("what", look_check.WHAT_BLANK),
    ],
)
def test_the_part_fix_refuses_an_empty_box(scene: Scene, field: str, reason: str) -> None:
    answer = _check(scene, **{field: " "})

    assert answer.kind == "cant" and reason in answer.text
    assert not scene.job.model_calls.exists()


@pytest.mark.parametrize("source", ["cropped", "new_place", "tiny"])
def test_the_part_fix_keeps_ineligible_pictures_waiting(scene: Scene, source: str) -> None:
    scene.job.chosen_plan = CLOTHES_PLAN
    scene.job.save(update_fields=["chosen_plan"])
    [old] = scene.produced.all()
    if source == "tiny":
        scene.job.product.longest_side_mm = 10
        scene.job.product.save(update_fields=["longest_side_mm"])
    else:
        old.sent = {"form": {"how": source}}
        old.save(update_fields=["sent"])

    answer = _check(scene)

    reason = look_check.PART_TINY if source == "tiny" else look_check.PART_REAL
    assert answer.kind == "made" and reason in answer.text
    assert fix_steps.FIX_STEPS not in answer.text
    assert scene.asked_changes.get().filings.get().look_checked is None
    assert not scene.job.model_calls.exists()


@pytest.mark.parametrize("picked", [None, 1])
def test_the_part_fix_uses_only_the_photo_picked_from_the_shop(
    scene: Scene,
    fake_model: FakeModel,
    picked: int | None,
    api: APIClient,
    session_id: str,
) -> None:
    add_picture(scene)
    fake_model.respond(part_photos.PURPOSE, {"number": picked})
    measurements(fake_model, 0.6, 0.6)
    fake_model.respond(
        "check_scene_picture",
        {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The extra handle remains."}},
    )
    [old] = scene.produced.all()
    scene.job.chosen_plan = CLOTHES_PLAN
    scene.job.save(update_fields=["chosen_plan"])
    scene.saved_person_in_shot = True
    scene.save(update_fields=["saved_person_in_shot"])

    answer = _check(scene)

    # The look line was found right, so a clothes ad's fix steps follow either way.
    assert fix_steps.FIX_STEPS in answer.text and fix_steps.PICTURE_FIRST in answer.text
    if picked is None:
        assert look_check.PART_NO_PHOTO in answer.text
        assert not handoffs(part_fix.WHOLE_PURPOSE)
        assert recorded(api, session_id, kind=notices.PART_PHOTO_NOT_FOUND.name)
        assert scene.asked_changes.get().filings.get().look_checked is not None
    else:
        [request] = handoffs(part_fix.WHOLE_PURPOSE)
        ref = scene.job.product.library.get(number=picked).file
        assert request["pictures"] == [old.file, ref]
        repaired = scene.produced.latest("version")
        checked = ModelCall.objects.filter(job=scene.job, purpose="check_scene_picture").latest(
            "pk"
        )
        assert [image["key"] for image in checked.images] == [repaired.file, ref]
        assert (repaired.sent or {})["part_fix"]["owner_photo"] is False
        assert recorded(api, session_id, kind=notices.PART_FIX_RAN.name)
        assert look_check.END_AGAIN not in answer.text
        assert look_check.PART_STILL_FLAGGED in answer.text
        assert product_flags.flagged(scene) == [repaired]
        # The guidance before filming still closes the answer, after the picture.
        body, closing = split_picture_answer(answer.text)
        assert closing and fix_steps.FIX_STEPS in body
        assert product_flags.FIRST_FLAG_FACT not in answer.text
        assert recorded(api, session_id, kind=notices.PART_FIX_STILL_FLAGGED.name)


def test_a_part_fix_that_changes_the_look_line_gets_no_steps(
    scene: Scene, fake_model: FakeModel
) -> None:
    scene.job.chosen_plan = CLOTHES_PLAN
    scene.job.save(update_fields=["chosen_plan"])
    scene.job.product.product_look_status = "ready"
    scene.job.product.save(update_fields=["product_look_status"])
    add_picture(scene)
    fake_model.respond(part_photos.PURPOSE, {"number": None})

    answer = _check(scene, look_line=[{"part": "parts", "text": "a cup and one handle"}])

    assert look_check.PART_NO_PHOTO in answer.text
    assert fix_steps.FIX_STEPS not in answer.text


def test_two_product_flags_prevent_a_paid_owner_part_fix(
    scene: Scene, api: APIClient, session_id: str
) -> None:
    _picture(scene, 2)
    _picture(scene, 3)
    add_picture(scene)

    answer = _check(scene)

    assert answer.kind == "cant"
    assert product_flags.REFUSAL.format(count=2) in answer.text
    assert not scene.job.model_calls.exists()
    assert scene.asked_changes.get().filings.get().look_checked is None
    assert recorded(api, session_id, kind=notices.THIRD_PRODUCT_DRAWING_REFUSED.name)


def test_an_attached_owner_picture_takes_priority_and_checks_the_repair(
    scene: Scene, fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    add_picture(scene)
    saved = scene.job.product.library.get(number=1).file
    [old] = scene.produced.all()
    old.sent = {
        "form": {"start_from": 1},
        "photos": [{"file": saved, "library_number": 1, "line": ONE_PHOTO_LINE}],
    }
    old.save(update_fields=["sent"])
    attachment = file_store.save("owner-correction.png", picture(512, 512, (90, 110, 130)))
    filing = scene.asked_changes.get().filings.get()
    filing.owner_message.attachments.create(
        kind=Attachment.Kind.PICTURE, file=attachment, position=1
    )
    measurements(fake_model, 0.6, 0.6)
    fake_model.respond("check_scene_picture", PICTURE_PASSES)

    answer = _check(scene)

    assert look_check.PART_PHOTO_OWNER in answer.text
    assert not handoffs(part_photos.PURPOSE)
    assert handoffs(part_fix.WHOLE_PURPOSE)[0]["pictures"] == [old.file, attachment]
    [checked] = scene.job.model_calls.filter(purpose="check_scene_picture")
    repaired = scene.produced.latest("version")
    assert [each["key"] for each in checked.images] == [repaired.file, attachment]
    reference = one_photo(repaired)
    assert reference is not None and reference.source.file == saved
    [(_, notice)] = recorded(api, session_id, kind=notices.PART_FIX_RAN.name)
    assert look_check.PART_PHOTO_OWNER in notice


def test_the_part_fix_does_not_replace_a_picture_after_the_shot_changes(
    scene: Scene,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
) -> None:
    add_picture(scene)
    fake_model.respond(part_photos.PURPOSE, {"number": 1})
    fake_model.respond("check_scene_picture", PICTURE_PASSES)

    def measure(_: Any) -> dict[str, dict[str, float]]:
        Scene.objects.filter(pk=scene.pk).update(shows="The mug from a different angle.")
        return {"box": {"left": 0, "top": 0, "right": 0.6, "bottom": 0.6}}

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, measure)

    answer = _check(scene)

    assert look_check.PART_STALE in answer.text
    assert scene.produced.count() == 1
    assert scene.asked_changes.get().filings.get().look_checked is None
    assert recorded(api, session_id, kind=notices.PART_FIX_STALE.name)


def test_a_saved_look_check_without_part_boxes_still_runs(scene: Scene) -> None:
    tool = look_check.CheckProductLook
    session = scene.job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=scene.job,
        agent=PRODUCER.name,
        tool=tool.name,
        call_id="saved-check",
        arguments={
            "scene": scene.number,
            "look_line": "right",
            "fix": look_check.SELF,
            "picture_change": "Keep only the original handle",
        },
        form_version=0,
    )

    answer = run_tool(PRODUCER, call, tool, restarted=True)

    assert answer.kind == "made"
    assert look_check.SELF_TOLD.format(scene=scene.number) in answer.text
    assert scene.asked_changes.get().filings.get().look_checked == call


def test_picker_outage_leaves_the_filing_waiting(scene: Scene, fake_model: FakeModel) -> None:
    add_picture(scene)
    fake_model.respond(part_photos.PURPOSE, OutsideServiceDown("Vision unavailable"))

    answer = _check(scene)

    assert look_check.PART_PICK_UNAVAILABLE in answer.text
    assert look_check.PART_NO_PHOTO not in answer.text
    assert scene.asked_changes.get().filings.get().look_checked is None
    assert not handoffs(part_fix.WHOLE_PURPOSE)


def test_part_repair_checks_for_running_work_before_spending(scene: Scene) -> None:
    [finished] = scene.steps.all()
    finished.status = SceneStep.Status.RUNNING
    finished.save(update_fields=["status"])

    answer = _check(scene)

    assert look_check.PART_STALE in answer.text
    assert scene.asked_changes.get().filings.get().look_checked is None
    assert not scene.job.model_calls.exists()


def test_part_repair_resumes_a_paid_picture_after_the_worker_stops(
    scene: Scene, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    class WorkerStopped(BaseException):
        pass

    def stop_before_check(*_: object, **__: object) -> None:
        raise WorkerStopped

    add_picture(scene)
    fake_model.respond(part_photos.PURPOSE, {"number": 1})
    measurements(fake_model, 0.6, 0.6)
    fake_model.draws(part_fix.WHOLE_PURPOSE, lambda _: picture(1152, 2048, (130, 110, 90)))
    call = _part_call(scene)
    tool = look_check.CheckProductLook
    with monkeypatch.context() as stopped:
        stopped.setattr(look_check, "check", stop_before_check)
        with pytest.raises(WorkerStopped):
            run_tool(PRODUCER, call, tool, restarted=False)

    [paid] = call.model_calls.filter(purpose=part_fix.WHOLE_PURPOSE)
    assert paid.outcome == ModelCall.Outcome.SUCCEEDED
    assert scene.produced.count() == 1

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    answer = run_tool(PRODUCER, call, tool, restarted=True)

    assert answer.kind == "made"
    assert isinstance(paid.output, dict)
    assert scene.produced.latest("version").file == paid.output["file"]
    assert fake_model.edits_asked == [(part_fix.WHOLE_PURPOSE, "1152x2048")]
    assert scene.asked_changes.get().filings.get().look_checked == call
