"""The copy finder (spec #1640 part 3.8): one vision call boxes the main part of the picture
model's copy of the product in a drawing, from the shop photo it was pasted from. The vision
call is faked."""

import io
from typing import Any

import PIL.Image
import pytest

from adforge import file_store
from chat.models import Session
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import copy_finder
from jobs.models import Job
from jobs.product_look import Box

from .conftest import shop_owner


@pytest.fixture
def job(db: None, fake_model: FakeModel) -> Job:
    made = Job.start(Session.objects.create(owner=shop_owner()))
    made.product.product_name = "Silver pendant"
    made.product.save(update_fields=["product_name"])
    return made


def saved(name: str, colour: tuple[int, int, int]) -> str:
    made = io.BytesIO()
    PIL.Image.new("RGB", (64, 64), colour).save(made, format="PNG")
    return file_store.save(name, made.getvalue())


@pytest.fixture
def photo() -> str:
    return saved("photo.png", (200, 200, 200))


@pytest.fixture
def drawing() -> str:
    return saved("drawing.png", (90, 120, 150))


def boxed(left: float, top: float, right: float, bottom: float) -> dict[str, Any]:
    return {"box": {"left": left, "top": top, "right": right, "bottom": bottom}}


def found(
    fake_model: FakeModel, job: Job, photo: str, drawing: str, answer: dict[str, Any]
) -> Box | None:
    fake_model.respond(copy_finder.PURPOSE, answer)
    return copy_finder.find_copy(job, photo, drawing)


def test_the_copy_is_boxed_in_shares_of_the_drawing(
    job: Job, photo: str, drawing: str, fake_model: FakeModel
) -> None:
    assert found(fake_model, job, photo, drawing, boxed(0.4, 0.3, 0.5, 0.45)) == Box(
        left=0.4, top=0.3, right=0.5, bottom=0.45
    )
    [asked] = [r for r in fake_model.asked if r.purpose == copy_finder.PURPOSE]
    assert asked.instructions == copy_finder.INSTRUCTIONS
    assert asked.handoff.model_dump() == {"product_name": "Silver pendant"}
    assert [image.label for image in asked.images] == ["Image 1", "Image 2"]
    assert [image.key for image in asked.images] == [photo, drawing]


def test_a_box_given_backwards_and_past_the_edges_is_clamped_and_sorted(
    job: Job, photo: str, drawing: str, fake_model: FakeModel
) -> None:
    assert found(fake_model, job, photo, drawing, boxed(1.2, 0.6, 0.7, -0.1)) == Box(
        left=0.7, top=0.0, right=1.0, bottom=0.6
    )


@pytest.mark.parametrize(
    "answer",
    [boxed(0, 0, 0, 0), boxed(0.4, 0.3, 0.4015, 0.5), boxed(0.4, 0.3, 0.5, 0.3015)],
    ids=["zero", "too narrow", "too short"],
)
def test_a_box_under_two_thousandths_wide_or_tall_is_no_copy(
    job: Job, photo: str, drawing: str, fake_model: FakeModel, answer: dict[str, Any]
) -> None:
    assert found(fake_model, job, photo, drawing, answer) is None


def test_the_same_drawing_is_searched_once_and_recorded_against_the_ad(
    job: Job, photo: str, drawing: str, fake_model: FakeModel
) -> None:
    first = found(fake_model, job, photo, drawing, boxed(0.4, 0.3, 0.5, 0.45))
    assert copy_finder.find_copy(job, photo, drawing) == first
    [call] = ModelCall.objects.filter(
        purpose=copy_finder.PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED
    )
    assert call.job_id == job.pk
