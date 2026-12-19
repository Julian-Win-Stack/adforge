import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents.loop import Refused
from agents.models import ToolCall
from agents.one_agent_pictures import POSE_DOES_NOT_FIT, UseShopPhoto
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter
from jobs import library, notices, pose_fit
from jobs.models import Job, Product, Scene

from .conftest import MUG_FRONT, HeldSteps, StandInCutOut, recorded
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

    with pytest.raises(Refused) as refused:
        tool.run(call)

    assert str(refused.value) == POSE_DOES_NOT_FIT.format(
        number=tool.library_item, why="The mug is upside down"
    )
    assert not steps.held and not call.scene_steps.exists()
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
