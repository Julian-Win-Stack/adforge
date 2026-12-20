"""A Producer's repair of the current drawn product, independent of an owner filing."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents import look_check
from agents.loop import ToolAnswer
from agents.loop import _run as run_tool
from agents.models import ToolCall
from agents.producer import PRODUCER
from agents.scene_agent import part_fix, product_flags
from agents.scene_agent.photos import ONE_PHOTO_LINE, one_photo
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import ModelRequestFailed, UnusableReply
from jobs import notices, part_photos, picture_rules, product_look
from jobs.library import CustomerPhoto
from jobs.models import Scene

from .conftest import handoffs, picture, recorded
from .test_part_fix import measurements
from .test_planned_real_pictures import add_picture
from .test_product_flags import _picture
from .test_product_flags import scene as scene
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db


def _call(scene: Scene, **values: Any) -> ToolCall:
    tool = look_check.FixProductPart
    session = scene.job.session
    assert session is not None
    return ToolCall.objects.create(
        job=scene.job,
        session=session,
        agent=PRODUCER.name,
        tool=tool.name,
        call_id=f"part-fix-{scene.job.tool_calls.count()}",
        arguments={
            "scene": scene.number,
            "part": "handle",
            "what": "Only one handle.",
            **values,
        },
    )


def _fix(scene: Scene, *, restarted: bool = False, **values: Any) -> ToolAnswer:
    return run_tool(
        PRODUCER, _call(scene, **values), look_check.FixProductPart, restarted=restarted
    )


def _one_photo_start(scene: Scene) -> tuple[str, str, str]:
    add_picture(scene, number=1)
    add_picture(scene, number=2)
    first = scene.job.product.library.get(number=1).file
    second = scene.job.product.library.get(number=2).file
    old = _picture(scene, 1, tool="draw_product_shot")
    old.file = file_store.save("old.png", picture(1152, 2048, (200, 200, 200)))
    old.ruling = {"status": "passed"}
    old.sent = {
        "form": {"start_from": 1},
        "photos": [{"file": first, "library_number": 1, "line": ONE_PHOTO_LINE}],
    }
    old.save(update_fields=["file", "ruling", "sent"])
    return old.file, first, second


@pytest.mark.parametrize("named", [None, 2])
def test_one_photo_repairs_use_the_saved_or_explicit_reference_without_a_vision_pick(
    scene: Scene, fake_model: FakeModel, api: APIClient, session_id: str, named: int | None
) -> None:
    old, first, second = _one_photo_start(scene)
    measurements(fake_model, 0.6, 0.6, 0.6, 0.6)
    fake_model.respond("check_scene_picture", PICTURE_PASSES, PICTURE_PASSES)

    answer = _fix(scene, photo=named)

    chosen, source = (
        (second, "named by the Producer") if named else (first, "saved as the shot's photo")
    )
    assert answer.kind == "made" and source in answer.text
    assert handoffs(part_fix.WHOLE_PURPOSE)[0]["pictures"] == [old, chosen]
    assert not handoffs(part_photos.PURPOSE)
    repaired = scene.produced.latest("version")
    saved = one_photo(repaired)
    assert saved is not None and saved.source.file == chosen
    checked = scene.job.model_calls.filter(purpose="check_scene_picture").latest("pk")
    assert [each["key"] for each in checked.images] == [repaired.file, chosen]
    [(_, notice)] = recorded(api, session_id, kind=notices.PART_FIX_RAN.name)
    assert source in notice

    # Replay a saved form that predates the optional photo field. Its repaired ancestor
    # supplies the chosen photo, with no new pick even if the scene plan still names photo 1.
    again = _fix(scene, restarted=True)
    assert again.kind == "made"
    assert handoffs(part_fix.WHOLE_PURPOSE)[-1]["pictures"] == [repaired.file, chosen]
    assert not handoffs(part_photos.PURPOSE)


def test_an_explicit_number_outside_the_shop_library_is_refused_before_spending(
    scene: Scene,
) -> None:
    _one_photo_start(scene)

    answer = _fix(scene, photo=999)

    assert answer.kind == "cant"
    assert "The library has no picture 999." in answer.text
    assert not scene.job.model_calls.exists()


@pytest.mark.parametrize(
    ("part", "what", "reason"),
    [(" ", "Only one handle.", look_check.PART_BLANK), ("handle", " ", look_check.WHAT_BLANK)],
)
def test_both_boxes_have_to_be_written(scene: Scene, part: str, what: str, reason: str) -> None:
    answer = _fix(scene, part=part, what=what)

    assert answer.kind == "cant" and reason in answer.text
    assert not scene.job.model_calls.exists()


@pytest.mark.parametrize("how", ["drawn_around", "new_place", "tiny"])
def test_the_check_repair_leaves_a_real_picture_or_tiny_product_alone(
    scene: Scene, how: str
) -> None:
    start = _picture(scene, 1, how=how)
    if how == "tiny":
        scene.job.product.longest_side_mm = 10
        scene.job.product.save(update_fields=["longest_side_mm"])

    answer = _fix(scene)

    reason = look_check.CHECK_PART_TINY if how == "tiny" else look_check.CHECK_PART_REAL
    assert reason in answer.text
    assert scene.produced.get() == start
    assert not scene.job.model_calls.exists()


@pytest.mark.parametrize(("picked", "still_flagged"), [(None, False), (1, False), (1, True)])
def test_the_producer_can_repair_a_picture_that_passed_the_check(
    scene: Scene,
    picked: int | None,
    still_flagged: bool,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
) -> None:
    old = _picture(scene, 1)
    old.file = file_store.save("old.png", picture(1152, 2048, (200, 200, 200)))
    old.ruling = {"status": "passed", "answers": None}
    old.save(update_fields=["file", "ruling"])
    add_picture(scene)
    fake_model.respond(part_photos.PURPOSE, {"number": picked})
    measurements(fake_model, 0.6, 0.6)
    checked = (
        {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The extra handle remains."}}
        if still_flagged
        else PICTURE_PASSES
    )
    fake_model.respond("check_scene_picture", checked)

    answer = _fix(scene)

    if picked is None:
        assert look_check.CHECK_PART_NO_PHOTO in answer.text
        assert look_check.PART_NO_PHOTO not in answer.text
        assert not handoffs(part_fix.WHOLE_PURPOSE)
        assert recorded(api, session_id, kind=notices.PART_FIX_NO_REFERENCE.name)
    else:
        photo = scene.job.product.library.get(number=picked)
        [request] = handoffs(part_fix.WHOLE_PURPOSE)
        assert request["pictures"] == [old.file, photo.file]
        repaired = scene.produced.latest("version")
        assert repaired.pk != old.pk
        assert one_photo(repaired) is None
        assert (repaired.sent or {})["part_fix"]["moment"] == "check"
        [(_, record)] = recorded(api, session_id, kind=notices.PART_FIX_RAN.name)
        assert "the check step" in record
        if still_flagged:
            assert product_flags.flagged(scene) == [repaired]
            assert answer.text.endswith(look_check.PART_STILL_FLAGGED)
            assert picture_rules.PART_FIX_ORDER not in answer.text


def test_picker_outage_can_retry_on_a_new_call(scene: Scene, fake_model: FakeModel) -> None:
    start = _picture(scene, 1)
    start.file = file_store.save("old-outage.png", picture(1152, 2048, (50, 140, 130)))
    start.save(update_fields=["file"])
    add_picture(scene)

    def recovered(request: Any) -> dict[str, None]:
        model_words, _ = request.handoff.around_images()
        assert "retry_call" not in model_words
        return {"number": None}

    fake_model.respond(
        part_photos.PURPOSE,
        UnusableReply("offline", input_tokens=0, output_tokens=0),
    )
    fake_model.answer_unscripted(part_photos.PURPOSE, recovered)

    outage = _fix(scene)

    assert look_check.PART_PICK_UNAVAILABLE in outage.text
    assert look_check.CHECK_PART_NO_PHOTO not in outage.text
    assert scene.job.model_calls.get(purpose=part_photos.PURPOSE).tool_call_id is None

    retry = _fix(scene)

    assert look_check.CHECK_PART_NO_PHOTO in retry.text
    assert scene.job.model_calls.filter(purpose=part_photos.PURPOSE).count() == 2
    assert not handoffs(part_fix.WHOLE_PURPOSE)


def test_a_target_changed_during_the_pick_creates_no_paid_edit(
    scene: Scene, fake_model: FakeModel
) -> None:
    start = _picture(scene, 1)
    start.file = file_store.save("old-target.png", picture(1152, 2048, (150, 70, 90)))
    start.save(update_fields=["file"])
    add_picture(scene)

    def pick(_: Any) -> dict[str, int]:
        Scene.objects.filter(pk=scene.pk).update(shows="A different view")
        return {"number": 1}

    fake_model.answer_unscripted(part_photos.PURPOSE, pick)

    answer = _fix(scene)

    assert look_check.PART_STALE in answer.text
    assert not scene.job.model_calls.filter(
        purpose__in=[part_fix.WHOLE_PURPOSE, product_look.BOX_PURPOSE]
    ).exists()


def test_a_second_flag_during_the_pick_refuses_the_edit(
    scene: Scene,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
) -> None:
    earlier = _picture(scene, 1)
    active = _picture(scene, 2)
    earlier.ruling = {"status": "passed"}
    earlier.save(update_fields=["ruling"])
    active.file = file_store.save("old-flag.png", picture(1152, 2048, (120, 90, 80)))
    active.save(update_fields=["file"])
    add_picture(scene)

    def pick(_: Any) -> dict[str, int]:
        earlier.ruling = active.ruling
        earlier.save(update_fields=["ruling"])
        return {"number": 1}

    fake_model.answer_unscripted(part_photos.PURPOSE, pick)

    answer = _fix(scene)

    assert product_flags.REFUSAL.format(count=2) in answer.text
    assert recorded(api, session_id, kind=notices.THIRD_PRODUCT_DRAWING_REFUSED.name)
    assert not scene.job.model_calls.filter(
        purpose__in=[part_fix.WHOLE_PURPOSE, product_look.BOX_PURPOSE]
    ).exists()


def test_a_restart_recovers_a_paid_repair_and_its_measured_size(
    scene: Scene, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    class WorkerStopped(BaseException):
        pass

    def stop_before_check(*_: object, **__: object) -> None:
        raise WorkerStopped

    old = _picture(scene, 1)
    old.file = file_store.save("old-restart.png", picture(1152, 2048, (110, 130, 150)))
    old.save(update_fields=["file"])
    add_picture(scene)
    fake_model.respond(part_photos.PURPOSE, {"number": 1})
    measurements(fake_model, 0.6, 0.6)
    fake_model.draws(part_fix.WHOLE_PURPOSE, lambda _: picture(1024, 1536, (170, 110, 130)))
    call = _call(scene)
    with monkeypatch.context() as stopped:
        stopped.setattr(look_check, "check", stop_before_check)
        with pytest.raises(WorkerStopped):
            run_tool(PRODUCER, call, look_check.FixProductPart, restarted=False)

    [paid] = call.model_calls.filter(purpose=part_fix.WHOLE_PURPOSE)
    assert paid.outcome == ModelCall.Outcome.SUCCEEDED
    assert scene.produced.count() == 1

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    answer = run_tool(PRODUCER, call, look_check.FixProductPart, restarted=True)

    assert answer.kind == "made"
    assert scene.produced.count() == 2
    assert len(fake_model.edits_asked) == 1
    assert call.model_calls.filter(purpose=product_look.BOX_PURPOSE).count() == 2


def test_after_a_part_repair_still_fails_the_answer_ends_with_changing_the_shot() -> None:
    film = picture_rules.BEFORE_FILM_FACT
    flag = product_flags.SECOND_FLAG_FACT.format(count=2)
    change = look_check.PART_STILL_FLAGGED
    answer = f"Picture ready.\n\n{film}\n\n{flag}\n\n{change}"

    assert picture_rules.split_picture_answer(answer) == (
        "Picture ready.",
        f"{film}\n\n{flag}\n\n{change}",
    )


@pytest.mark.parametrize("restriction", ["excluded", "how-to"])
def test_named_photo_must_be_allowed_in_the_scene(
    scene: Scene, api: APIClient, session_id: str, restriction: str
) -> None:
    _one_photo_start(scene)
    if restriction == "excluded":
        scene.excluded = [2]
        scene.save(update_fields=["excluded"])
    else:
        scene.job.product.library.filter(number=2).update(kind="how-to")

    answer = _fix(scene, photo=2)

    assert answer.kind == "cant" and restriction in answer.text
    assert not scene.job.model_calls.exists()
    [(_, notice)] = recorded(api, session_id, kind=notices.PART_FIX_PHOTO_UNAVAILABLE.name)
    assert restriction in notice


def test_named_photo_is_revalidated_inside_the_repair_lease(
    scene: Scene, api: APIClient, session_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _one_photo_start(scene)
    changed = file_store.save("new-library-file.png", picture(1152, 2048, (100, 100, 100)))

    @contextmanager
    def photo_changed_before_lease(*args: str) -> Iterator[None]:
        scene.job.product.library.filter(number=2).update(file=changed)
        yield

    monkeypatch.setattr(look_check, "one_at_a_time", photo_changed_before_lease)

    answer = _fix(scene, photo=2)

    assert answer.kind == "cant" and "changed before the part fix" in answer.text
    assert not scene.job.model_calls.exists()
    [(_, notice)] = recorded(api, session_id, kind=notices.PART_FIX_PHOTO_UNAVAILABLE.name)
    assert "changed before the part fix" in notice


@pytest.mark.parametrize("first_answer", [{"number": None}, ModelRequestFailed("unanswered")])
def test_the_part_repair_looks_beyond_a_saved_source_only_when_it_cannot_show_the_part(
    scene: Scene,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    first_answer: dict[str, int | None] | ModelRequestFailed,
) -> None:
    old, saved, shop = _one_photo_start(scene)
    add_picture(scene, number=3, source=CustomerPhoto(photo=3).model_dump())
    customer = scene.job.product.library.get(number=3).file
    fake_model.respond(part_photos.PURPOSE, first_answer, {"number": None}, {"number": 3})
    measurements(fake_model, 0.6, 0.6)
    fake_model.respond("check_scene_picture", PICTURE_PASSES)

    answer = _fix(scene)

    pictures = [
        [image["key"] for image in receipt.images]
        for receipt in scene.job.model_calls.filter(purpose=part_photos.PURPOSE).order_by("pk")
    ]
    if isinstance(first_answer, ModelRequestFailed):
        assert pictures == [[old, saved]]
        assert look_check.PART_PICK_UNAVAILABLE in answer.text
        assert not handoffs(part_fix.WHOLE_PURPOSE)
        return
    assert pictures == [[old, saved], [old, shop], [old, customer]]
    assert answer.kind == "made" and look_check.PART_PHOTO_CUSTOMER in answer.text
    [request] = handoffs(part_fix.WHOLE_PURPOSE)
    assert request["pictures"] == [old, customer]
    assert recorded(api, session_id, kind=notices.CUSTOMER_PHOTO_PART_SOURCE.name)
