"""Planned product shots use a real picture when it can be laid in the frame."""

from typing import Any

import pytest

from adforge import file_store
from agents.one_agent_scenes import around_person, around_picture
from gateway.fake import FakeModel
from jobs import picture_rules, product_edges, real_pictures
from jobs.library import LookFrame, Made, OwnerPart, PagePhoto, library_of
from jobs.models import Job, Product, Scene

from .conftest import MUG_SIDE, picture

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene() -> Scene:
    return Scene.objects.create(
        job=Job.objects.create(product=Product.objects.create()),
        number=1,
        kind=Scene.Kind.SILENT,
        on_screen="product",
        product_motion="still",
        photo_this_way="1",
    )


def add_picture(scene: Scene, **record: Any) -> None:
    number = record.pop("number", 1)
    file = file_store.save("side.png", record.pop("content", MUG_SIDE))
    label = {
        "kind": "side",
        "side": "front",
        "alone": "yes",
        "colour": "green",
        "label": "The product from the front.",
    }
    fields = {"source": PagePhoto(photo=number).model_dump(), **label, **record}
    scene.job.product.library.create(number=number, file=file, **fields)


def test_the_plan_can_keep_an_original_picture(scene: Scene, fake_model: FakeModel) -> None:
    add_picture(scene)
    [original] = library_of(scene.job)
    assert around_picture(scene, 1, None) == (original, "")


@pytest.mark.parametrize(
    ("record", "why"),
    [
        ({"number": 2, "source": Made(references=[1]).model_dump()}, "not a real picture"),
        ({"kind": "how-to"}, "is a how-to photo"),
        ({"source": OwnerPart(part="The lid.").model_dump()}, "doesn't hold it"),
        ({"content": picture(320, 280, (100, 120, 140))}, "under the 400 pixel detail line"),
        ({"source": LookFrame(video=1, second=0, customer=True).model_dump()}, "customer's face"),
    ],
)
def test_the_drawing_can_leave_a_picture_that_cannot_be_laid(
    scene: Scene, fake_model: FakeModel, record: dict[str, Any], why: str
) -> None:
    number = record.get("number", 1)
    if number != 1:
        add_picture(scene)
    add_picture(scene, **record)
    photo, reason = around_picture(scene, number, None)
    assert photo is None and why in reason


def test_the_plan_names_the_crop_when_its_picture_is_cut_off(
    scene: Scene, fake_model: FakeModel
) -> None:
    fake_model.respond(product_edges.PURPOSE, {"edges_cut": ["left"], "whole_product": False})
    add_picture(scene)
    assert around_picture(scene, 1, None)[0] is None
    answer = real_pictures.before_pictures(scene.job, [scene])
    assert "cuts the product off (left)" in answer
    assert "library_item 1, method crop" in answer
    assert answer.endswith("filmed as a push in.")


def test_the_last_resort_appears_once_for_only_the_product_scenes(scene: Scene) -> None:
    scene.photo_this_way = "none"
    other = Scene(job=scene.job, number=2, kind=Scene.Kind.SILENT, product_motion="still")
    text = Scene(job=scene.job, number=3, kind=Scene.Kind.TEXT, product_motion="still")

    answer = real_pictures.before_pictures(scene.job, [text, other, scene])

    assert answer.count(picture_rules.LAST_RESORT_FACT) == 1
    assert answer.endswith(picture_rules.LAST_RESORT_FACT)
    assert "Scene 1:" in answer and "Scene 2:" in answer and "Scene 3:" not in answer


def test_a_person_without_a_saved_cast_portrait_is_not_chosen(scene: Scene) -> None:
    assert around_person(scene, ["Unknown"]) is None


def test_a_customer_frame_without_a_portrait_is_not_promised_in_the_plan(
    scene: Scene, fake_model: FakeModel
) -> None:
    add_picture(scene, source=LookFrame(video=1, second=0, customer=True).model_dump())

    answer = real_pictures.before_pictures(scene.job, [scene])

    assert "no cast member with a portrait" in answer
    assert "Code keeps picture" not in answer
