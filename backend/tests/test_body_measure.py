"""The person measure (spec #1640 part 5.3): one vision call reads known body parts of the
person who wears or holds the product, and code turns them into pixels per centimetre at the
product, or a sentence saying why it can't, or no person. The vision call is faked."""

import io
from typing import Any

import PIL.Image
import pytest

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Session
from gateway.fake import FakeModel
from gateway.gateway import call_model
from gateway.models import ModelCall
from gateway.types import Handoff, Image
from jobs import body_measure, notices
from jobs.body_measure import BodyScale, Measured, scale_of
from jobs.models import Job

from .conftest import shop_owner

# Unit tests read a 1000 x 1000 picture, so a point's number is its pixel.
SIDE = 1000


def pair(length: float, y: int = 500) -> dict[str, Any]:
    """Two points `length` pixels apart across a 1000 px wide picture."""
    return {"first": {"x": 100, "y": y}, "second": {"x": 100 + round(length), "y": y}}


def answer(person: str = "adult", **parts: float) -> dict[str, Any]:
    """The measure's answer with these parts, each `length` pixels long."""
    return {
        "person": person,
        "product_on": "neck" if person != "none" else "none",
        "product_box": {"left": 480, "top": 400, "right": 520, "bottom": 460},
        "longest_side_readable": True,
        "readable_why": "the pendant lies flat to the camera",
        "pupils": None,
        "neck": None,
        "knuckles": None,
        "fingertip": None,
        "face": None,
        **{part: pair(length) for part, length in parts.items()},
    }


def side_on(**parts: float) -> dict[str, Any]:
    """The answer with a product whose longest side can't be read."""
    return {
        **answer("adult", **parts),
        "longest_side_readable": False,
        "readable_why": "it is side-on",
    }


def measured(person: str = "adult", **parts: float) -> Measured:
    return Measured.model_validate(answer(person, **parts))


def scale(person: str = "adult", **parts: float) -> BodyScale | str:
    return scale_of(measured(person, **parts), SIDE, SIDE)


def test_parts_that_agree_give_their_median_pixels_per_centimetre() -> None:
    found = scale(pupils=63, neck=100)
    assert isinstance(found, BodyScale)
    assert found.per_cm == pytest.approx(10)
    assert found.picked == "median"
    assert not found.rough
    assert found.form() == {
        "person": "adult",
        "parts_px_per_cm": {"pupils": 10.0, "neck": 10.0},
        "picked": "median",
        "px_per_cm": 10.0,
    }


def test_a_hand_turned_side_on_is_dropped_as_the_part_farthest_from_the_others() -> None:
    found = scale(pupils=63, neck=102, face=130, knuckles=40)
    assert isinstance(found, BodyScale)
    assert set(found.parts) == {"pupils", "neck", "face"}
    assert found.per_cm == pytest.approx(10)


def test_two_parts_half_again_apart_give_the_disagree_sentence() -> None:
    assert scale(pupils=63, neck=150) == "the person's parts disagree on the scale"


def test_parts_that_still_disagree_after_dropping_the_outlier_give_the_disagree_sentence() -> None:
    # 10, 14 and 20 px a centimetre: the 20 is dropped, and 10 against 14 still disagree.
    assert scale(pupils=63, neck=140, face=260) == "the person's parts disagree on the scale"


def test_a_thumbnail_alone_gives_a_rough_scale() -> None:
    found = scale(thumbnail=14)
    assert isinstance(found, BodyScale)
    assert found.per_cm == pytest.approx(10)
    assert found.picked == "thumbnail"
    assert found.rough


def test_a_thumbnail_is_not_used_when_another_part_measures() -> None:
    found = scale(neck=100, thumbnail=28)
    assert isinstance(found, BodyScale)
    assert set(found.parts) == {"neck"}
    assert found.per_cm == pytest.approx(10)
    assert not found.rough


def test_a_fingertip_alone_gives_no_measure() -> None:
    assert scale(fingertip=16) == "no part of the person could be measured"


def test_no_part_gives_no_measure() -> None:
    assert scale() == "no part of the person could be measured"


def test_a_part_under_ten_pixels_is_too_short_to_measure() -> None:
    found = scale(pupils=6, neck=100)
    assert isinstance(found, BodyScale)
    assert set(found.parts) == {"neck"}


def test_a_child_is_measured_with_a_childs_sizes() -> None:
    found = scale("child", pupils=54, neck=80, knuckles=62, face=105)
    assert isinstance(found, BodyScale)
    assert found.per_cm == pytest.approx(10)
    assert found.person == "child"


def test_no_person_is_said() -> None:
    assert scale("none") == "no person wears or holds the product"


def test_parts_are_measured_in_the_pictures_own_pixels() -> None:
    # Points are thousandths of the width and height: 63 across a 2000 px picture is 126 px.
    found = scale_of(measured(pupils=63), 2000, 1000)
    assert isinstance(found, BodyScale)
    assert found.per_cm == pytest.approx(20)


def test_a_side_that_cant_be_read_says_why() -> None:
    turned = Measured.model_validate(side_on(neck=100))
    assert body_measure.unreadable(turned) == (
        "the product's longest side can't be read off this picture (it is side-on)"
    )
    assert body_measure.unreadable(measured(neck=100)) == ""


# person_scale: the vision call faked at the gateway.


@pytest.fixture
def job(db: None, fake_model: FakeModel) -> Job:
    made = Job.start(Session.objects.create(owner=shop_owner()))
    made.product.product_name = "Silver pendant"
    made.product.save(update_fields=["product_name"])
    return made


@pytest.fixture
def picture() -> str:
    made = io.BytesIO()
    PIL.Image.new("RGB", (1080, 1920), (200, 180, 160)).save(made, format="PNG")
    return file_store.save("picture.png", made.getvalue())


def measuring(fake_model: FakeModel, *outcomes: dict[str, Any] | BaseException) -> None:
    fake_model.respond(body_measure.PURPOSE, *outcomes)


def test_a_person_who_wears_the_product_gives_a_scale_at_the_frames_size(
    job: Job, picture: str, fake_model: FakeModel
) -> None:
    # 63 thousandths of 1080 px is 68.04 px between the pupils: 10.8 px a centimetre.
    measuring(fake_model, answer(pupils=63))
    found = body_measure.person_scale(job, picture)
    assert isinstance(found, BodyScale)
    assert found.per_cm == pytest.approx(10.8)
    [asked] = [r for r in fake_model.asked if r.purpose == body_measure.PURPOSE]
    assert asked.instructions == body_measure.INSTRUCTIONS
    assert asked.handoff.model_dump() == {"product_name": "Silver pendant", "rules_version": 2}
    assert [image.label for image in asked.images] == ["The picture"]


def test_no_person_gives_none(job: Job, picture: str, fake_model: FakeModel) -> None:
    measuring(fake_model, answer("none"))
    assert body_measure.person_scale(job, picture) is None


def test_a_side_that_cant_be_read_gives_its_sentence(
    job: Job, picture: str, fake_model: FakeModel
) -> None:
    measuring(fake_model, side_on(pupils=63))
    assert body_measure.person_scale(job, picture) == (
        "the product's longest side can't be read off this picture (it is side-on)"
    )


def test_a_person_with_nothing_measurable_gives_its_sentence(
    job: Job, picture: str, fake_model: FakeModel
) -> None:
    measuring(fake_model, answer(fingertip=16))
    assert body_measure.person_scale(job, picture) == "no part of the person could be measured"


def test_a_failed_call_gives_a_sentence_and_a_notice_never_an_error(
    job: Job, picture: str, fake_model: FakeModel
) -> None:
    measuring(fake_model, *[OutsideServiceDown("vision is down")] * 10)
    found = body_measure.person_scale(job, picture)
    assert found == "the measure failed (OutsideServiceDown)"
    job.refresh_from_db()
    assert [
        warning["kind"]
        for warning in notices.warnings_for_ad(job)
        if warning["kind"] == notices.PERSON_MEASURE_FAILED.name
    ] == [notices.PERSON_MEASURE_FAILED.name]


def test_the_same_picture_is_measured_once_and_recorded_against_the_ad(
    job: Job, picture: str, fake_model: FakeModel
) -> None:
    measuring(fake_model, answer(pupils=63))
    first = body_measure.person_scale(job, picture)
    second = body_measure.person_scale(job, picture)
    assert first == second
    [call] = ModelCall.objects.filter(
        purpose=body_measure.PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED
    )
    assert call.job_id == job.pk


def test_the_new_measure_ignores_an_answer_saved_with_the_old_words_once(
    job: Job, picture: str, fake_model: FakeModel
) -> None:
    class OldHandoff(Handoff):
        product_name: str

    measuring(fake_model, side_on(pupils=63), answer(pupils=63))
    old = call_model(
        job=job,
        purpose=body_measure.PURPOSE,
        instructions="Measure the person and the product using the old rules.",
        handoff=OldHandoff(product_name="Silver pendant"),
        output=Measured,
        images=[Image("The picture", picture)],
        pay_once=True,
    )
    assert not old.longest_side_readable

    first = body_measure.person_scale(job, picture)
    second = body_measure.person_scale(job, picture)

    assert isinstance(first, BodyScale)
    assert first == second
    assert (
        ModelCall.objects.filter(
            purpose=body_measure.PURPOSE, outcome=ModelCall.Outcome.SUCCEEDED
        ).count()
        == 2
    )
