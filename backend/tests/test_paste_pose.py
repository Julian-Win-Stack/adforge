from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.db import connection
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents.loop import Refused
from agents.models import ToolCall
from agents.one_agent_pictures import POSE_DOES_NOT_FIT, UseShopPhoto
from gateway.fake import FakeModel
from gateway.gateway import charged_to
from gateway.models import ModelCall
from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter
from jobs import library, notices, pose_fit
from jobs.models import Job, Product, Scene

from .conftest import MUG_FRONT, HeldSteps, StandInCutOut, WorkerStopped, recorded
from .test_use_shop_photo_new_place import plain_photo


@pytest.fixture
def job(session_id: str) -> Job:
    product = Product.objects.create(session_id=session_id, product_name="Mug")
    job = Job.objects.create(session_id=session_id, product=product, status=Job.Status.PLANNED)
    Scene.objects.create(job=job, number=1, shows="A mug on a table", on_screen="product")
    return job


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "reply"),
    [
        ("valid.png", BlockedBySafetyFilter("Picture rejected")),
        ("valid.png", AnswerTookTooLong("Timed out")),
        ("valid.png", OutsideServiceDown("Vision is down")),
        ("valid.png", {"fits": False}),
        ("invalid.png", None),
        ("missing.png", None),
    ],
    ids=["safety", "timeout", "outage", "unusable", "unreadable", "missing"],
)
def test_an_unanswered_question_allows_the_paste_and_records_the_failure(
    job: Job, api: APIClient, fake_model: FakeModel, name: str, reply: object
) -> None:
    if name == "valid.png":
        name = file_store.save(name, MUG_FRONT)
        assert isinstance(reply, (dict, Exception))
        fake_model.respond(pose_fit.PURPOSE, reply)
    elif name == "invalid.png":
        name = file_store.save(name, b"not a picture")

    assert pose_fit.ask(job, name, "A mug on a table", scene=1) is None
    assert len(recorded(api, str(job.session_id), kind=notices.POSE_FIT_UNANSWERED.name)) == 1


@pytest.mark.django_db
def test_the_same_photo_and_words_use_the_answer_already_paid_for(
    job: Job, fake_model: FakeModel
) -> None:
    photo = file_store.save("mug.png", MUG_FRONT)
    why = "The mug is upside down."
    fake_model.respond(pose_fit.PURPOSE, {"fits": False, "why": why})

    assert pose_fit.ask(job, photo, "A mug on a table", scene=1) == why
    assert pose_fit.ask(job, photo, "A mug on a table", scene=1) == why
    assert ModelCall.objects.filter(job=job, purpose=pose_fit.PURPOSE).count() == 1


@pytest.mark.django_db
def test_a_missing_photo_can_be_checked_after_it_is_restored(
    job: Job, fake_model: FakeModel
) -> None:
    photo = "restored-mug.png"
    why = "The mug is upside down."
    assert pose_fit.ask(job, photo, "A mug on a table", scene=1) is None
    assert not ModelCall.objects.filter(job=job, purpose=pose_fit.PURPOSE).exists()

    file_store.keep_as(photo, MUG_FRONT)
    fake_model.respond(pose_fit.PURPOSE, {"fits": False, "why": why})

    assert pose_fit.ask(job, photo, "A mug on a table", scene=1) == why
    assert ModelCall.objects.filter(job=job, purpose=pose_fit.PURPOSE).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_pose_checks_share_one_request(job: Job, fake_model: FakeModel) -> None:
    photo = file_store.save("mug.png", MUG_FRONT)
    why = "The mug is upside down."
    first_request = Event()
    second_check = Event()
    finish_request = Event()

    def answer(_: object) -> dict[str, object]:
        first_request.set()
        assert finish_request.wait(10)
        return {"fits": False, "why": why}

    def check(started: Event | None = None) -> str | None:
        try:
            if started is not None:
                started.set()
            return pose_fit.ask(job, photo, "A mug on a table", scene=1)
        finally:
            connection.close()

    fake_model.answer_unscripted(pose_fit.PURPOSE, answer)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(check)
        try:
            assert first_request.wait(10)
            second = workers.submit(check, second_check)
            assert second_check.wait(10)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.5)
            assert ModelCall.objects.filter(job=job, purpose=pose_fit.PURPOSE).count() == 1
        finally:
            finish_request.set()
        assert first.result(timeout=10) == second.result(timeout=10) == why

    assert ModelCall.objects.filter(job=job, purpose=pose_fit.PURPOSE).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("interrupted", [False, True], ids=["failed", "interrupted"])
def test_a_paste_retry_uses_an_unanswered_receipt_without_asking_again(
    job: Job, api: APIClient, fake_model: FakeModel, interrupted: bool
) -> None:
    photo = file_store.save("mug.png", MUG_FRONT)
    if interrupted:
        fake_model.respond(pose_fit.PURPOSE, WorkerStopped())
        with pytest.raises(WorkerStopped):
            pose_fit.ask(job, photo, "A mug on a table", scene=1)
    else:
        fake_model.respond(pose_fit.PURPOSE, OutsideServiceDown("Vision is down"))
        assert pose_fit.ask(job, photo, "A mug on a table", scene=1) is None

    assert pose_fit.ask(job, photo, "A mug on a table", scene=1) is None
    (receipt,) = ModelCall.objects.filter(job=job, purpose=pose_fit.PURPOSE)
    assert receipt.outcome == (
        ModelCall.Outcome.STARTED if interrupted else ModelCall.Outcome.FAILED
    )
    (notice,) = recorded(api, str(job.session_id), kind=notices.POSE_FIT_UNANSWERED.name)
    assert ("interrupted" if interrupted else "OutsideServiceDown") in notice[1]


def paste_call(job: Job, **boxes: object) -> tuple[UseShopPhoto, ToolCall]:
    photo = library.add_to_library(
        job,
        file_store.save("mug.png", plain_photo(1200)),
        library.PictureLabel(
            kind="side", side="front", alone="yes", colour="white", label="A mug."
        ),
        library.PagePhoto(photo=1),
    )
    arguments = {
        "scene": 1,
        "library_item": photo.number,
        "place_and_light": "A wooden table in daylight",
        "real_product_in_scene": True,
        "sharpen": False,
    } | boxes
    session_id = job.session_id
    assert session_id is not None
    return UseShopPhoto.model_validate(arguments), ToolCall.objects.create(
        session_id=session_id, agent="producer", tool=UseShopPhoto.name, arguments=arguments
    )


@pytest.mark.django_db(transaction=True)
def test_a_pose_that_cannot_fit_refuses_before_creating_the_picture_step(
    job: Job, api: APIClient, fake_model: FakeModel, cut_out: StandInCutOut, steps: HeldSteps
) -> None:
    tool, call = paste_call(job)
    fake_model.respond(pose_fit.PURPOSE, {"fits": False, "why": "The mug is upside down."})

    with charged_to(call), pytest.raises(Refused) as refused:
        tool.run(call)

    assert str(refused.value) == POSE_DOES_NOT_FIT.format(
        number=tool.library_item, why="The mug is upside down"
    )
    assert not steps.held and not call.scene_steps.exists()
    assert call.cost_usd() == 0
    receipt = ModelCall.objects.get(purpose=pose_fit.PURPOSE, job=job)
    assert receipt.cost_usd and receipt.cost_usd > 0
    assert receipt.tool_call_id is None
    assert len(recorded(api, str(job.session_id), kind=notices.PASTE_POSE_DOES_NOT_FIT.name)) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("enabled", "explicit", "asked"),
    [(False, True, False), (True, True, True), (True, False, False)],
    ids=["switched-off", "unanswered", "ordinary-plain-photo"],
)
def test_the_paste_still_starts_when_the_check_cannot_refuse(
    job: Job,
    fake_model: FakeModel,
    cut_out: StandInCutOut,
    steps: HeldSteps,
    settings: Settings,
    enabled: bool,
    explicit: bool,
    asked: bool,
) -> None:
    settings.POSE_FIT_BEFORE_PASTE = enabled
    tool, call = paste_call(job, real_product_in_scene=explicit)
    fake_model.respond(pose_fit.PURPOSE, OutsideServiceDown("Vision is down"))

    assert str(tool.run(call)).startswith("Started fitting")
    assert len(steps.held) == 1
    assert ModelCall.objects.filter(job=job, purpose=pose_fit.PURPOSE).count() == int(asked)
