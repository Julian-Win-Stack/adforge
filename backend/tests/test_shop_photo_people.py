"""Shop-photo people are labelled once and read from the saved library at the plan."""

import pytest

from adforge import file_store
from agents.plan_card import _plan_guidance
from gateway.fake import FakeModel
from jobs import library_items, photo_people, product_edges, real_pictures, tasks
from jobs.library import PagePhoto
from jobs.models import Job, Product
from jobs.picture_rules import ONE_PHOTO_PLAN_FACT

from .conftest import photo


@pytest.mark.django_db
@pytest.mark.parametrize("person", ["body", "hands only", "none", ""])
def test_plan_reads_the_people_in_listed_photos(person: str, fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    job.product.library.create(
        number=1,
        file=file_store.save("mug.png", photo(1)),
        source=PagePhoto(photo=1).model_dump(),
        kind="side",
        side="front",
        alone="no",
        colour="green",
        label="A mug seen from the front.",
        person=person,
    )
    real_pictures.prepare(job)
    earlier = len(fake_model.asked)

    pictures = real_pictures.list_for(job)
    guidance = _plan_guidance(job, [])

    assert (real_pictures.SHOWS_SHOP_PERSON in pictures) is (person == "body")
    assert (real_pictures.SHOP_PERSON_PLAN_FACT in guidance) is (person == "body")
    if person == "body":
        side = library_items.photo_side_label("front")
        assert f"{side} {real_pictures.SHOWS_SHOP_PERSON}" in pictures
        expected = "\n".join((pictures, ONE_PHOTO_PLAN_FACT, real_pictures.SHOP_PERSON_PLAN_FACT))
        assert expected in guidance
    assert len(fake_model.asked) == earlier


@pytest.mark.django_db(transaction=True)
def test_background_preparation_fills_an_old_label_once(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    row = job.product.library.create(
        number=1,
        file=file_store.save("legacy-mug.png", photo(1)),
        source=PagePhoto(photo=1).model_dump(),
        kind="side",
        side="front",
        alone="no",
        colour="green",
        label="A mug seen from the front.",
    )
    fake_model.respond(photo_people.PURPOSE, {"person": "body"})

    assert row.person == ""
    tasks.prepare_real_pictures(str(job.pk))
    tasks.prepare_real_pictures(str(job.pk))

    row.refresh_from_db()
    assert row.person == "body"
    assert job.model_calls.filter(purpose=photo_people.PURPOSE).count() == 1
    assert real_pictures.SHOWS_SHOP_PERSON in real_pictures.list_for(job)


@pytest.mark.django_db
def test_a_new_owner_photo_keeps_the_person_from_its_label(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    file = file_store.save("owner-mug.png", photo(1))
    fake_model.respond(
        "label_photo",
        {
            "kind": "in-use",
            "side": "front",
            "alone": "no",
            "colour": "none",
            "target": "",
            "label": "A mug held in two hands.",
            "person": "hands only",
        },
    )

    saved = library_items.add_owner_photo(job, file, file, "the mug")

    assert saved is not None and saved.person == "hands only"
    assert job.product.library.get(number=saved.number).person == "hands only"


@pytest.mark.django_db(transaction=True)
def test_cold_plan_photo_checks_are_read_only(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    row = job.product.library.create(
        number=1,
        file=file_store.save("cold-mug.png", photo(1)),
        source=PagePhoto(photo=1).model_dump(),
        kind="side",
        side="front",
        alone="no",
        colour="green",
        label="A mug seen from the front.",
        on_screen="no",
    )

    listing = real_pictures.list_for(job, saved_only=True)
    assert listing in _plan_guidance(job, [])
    assert product_edges.UNKNOWN.line() in listing
    assert real_pictures.SHOP_PERSON_PLAN_FACT not in _plan_guidance(job, [])
    row.refresh_from_db()
    assert row.words is None and row.person == ""
    assert fake_model.asked == []
