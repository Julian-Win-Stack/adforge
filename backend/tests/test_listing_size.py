"""Product dimensions from the saved listing, before measurements from shop photos."""

import io
from typing import Any

import PIL.Image
import pytest
from django.db.models.signals import post_save

from adforge import file_store
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import ModelRequest, UnusableReply
from jobs import body_measure, library, library_items, listing_size, product_look
from jobs.models import Job, Product, ProductPhoto

from .conftest import LABELLED, LOOK_WRITTEN
from .test_producer_restarts import WorkerStopped, the_worker_stops

PURPOSE = "read_listing_size"


@pytest.fixture
def listing_job() -> Job:
    product = Product.objects.create(
        product_url="https://example.test/product",
        page_html_key=file_store.save("tests/listing.html", b"<title>The listing title</title>"),
        page_text="The product is available in two finishes.",
        page_text_full="The product is available in two finishes. Full listing description.",
        product_options=["Oak", "Walnut"],
        product_name="Name on the Product card",
    )
    job = Job.objects.create(product=product)
    _put_photo(job, 1, 150, measured=False)
    return job


def _put_photo(
    job: Job, position: int, width: int, *, measured: bool, customer: bool = False
) -> None:
    data = io.BytesIO()
    PIL.Image.new("RGB", (width, 100), "white").save(data, format="PNG")
    key = file_store.save(f"tests/listing-{position}.png", data.getvalue())
    label = library.PictureLabel.model_validate(
        {
            **LABELLED,
            "kind": "chart" if measured else "in-use",
            "alone": "no",
            "person": "hands only",
            "states_measurement": measured,
        }
    )
    library.add_to_library(
        job,
        key,
        label,
        library.CustomerPhoto(photo=position) if customer else library.PagePhoto(photo=position),
        check_on_screen=False,
    )


def _measurement(
    value: float,
    unit: str,
    part: str = "whole product",
    where: str = "the description",
    *,
    buyer_picked: bool = False,
    width_mm: float | None = None,
) -> dict[str, Any]:
    return {
        "words": f"{value} {unit}",
        "number": value,
        "unit": unit,
        "part": part,
        "where": where,
        "buyer_picked": buyer_picked,
        "width_mm": width_mm,
    }


@pytest.mark.django_db(transaction=True)
def test_the_reader_uses_the_largest_labelled_images_and_picks_the_longest_main_dimension(
    listing_job: Job, fake_model: FakeModel
) -> None:
    for position, width in enumerate([100, 300, 2700, 500, 200, 600, 400], start=2):
        _put_photo(listing_job, position, width, measured=True)

    def read(request: ModelRequest[Any]) -> dict[str, Any]:
        listing_job.product.refresh_from_db()
        assert listing_job.product.product_look_status == product_look.READY
        assert listing_job.product.longest_side_status == product_look.SIZE_PENDING
        assert request.handoff.model_dump() == {
            "product_url": "https://example.test/product",
            "title": "The listing title",
            "options": ["Oak", "Walnut"],
            "page_text": "The product is available in two finishes. Full listing description.",
        }
        assert listing_size.PICTURE_INSTRUCTION in request.instructions
        assert [image.label for image in request.images] == [
            f"Library picture {number}" for number in (4, 7, 5, 8, 3, 6)
        ]
        assert [PIL.Image.open(io.BytesIO(image.data)).width for image in request.images] == [
            2700,
            600,
            500,
            400,
            300,
            200,
        ]
        return {
            "measurements": [
                _measurement(20, "cm", where="a picture"),
                _measurement(11, "″", "main piece", "a picture"),
                _measurement(0.8, "ft"),
                _measurement(7, "ft", "chain, cord or strap"),
                _measurement(300, "mm", "band or wire"),
                _measurement(500, "g", "whole product"),
                _measurement(300, "ml", "whole product"),
                _measurement(46, "EU", "clothing size"),
                _measurement(4, "ft", "pack count"),
                _measurement(1, "m", "packaging"),
            ]
        }

    fake_model.answer_unscripted(PURPOSE, read)
    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_mm == pytest.approx(279.4)
    assert listing_job.product.longest_side_from == "listing"
    assert listing_job.product.longest_side_status == product_look.SIZE_DONE
    assert not ModelCall.objects.filter(purpose=body_measure.PURPOSE).exists()
    [call] = ModelCall.objects.filter(purpose=PURPOSE)
    assert call.job_id == listing_job.pk and call.tool_call_id is None
    product_look.ensure(listing_job)
    assert ModelCall.objects.filter(purpose=PURPOSE).count() == 1


@pytest.mark.django_db(transaction=True)
def test_buyer_picked_sizes_are_saved_as_a_range_and_pass_on_to_photos(
    listing_job: Job, fake_model: FakeModel
) -> None:
    def read(request: ModelRequest[Any]) -> dict[str, Any]:
        assert not request.images
        assert listing_size.PICTURE_SOURCE not in request.instructions
        return {
            "measurements": [
                _measurement(18, "US", "ring size", "an option or variant name", width_mm=22),
                _measurement(4, "US", "ring size", "an option or variant name", width_mm=15),
                _measurement(
                    18, "cm", "main piece", "an option or variant name", buyer_picked=True
                ),
                _measurement(
                    16, "cm", "main piece", "an option or variant name", buyer_picked=True
                ),
            ]
        }

    fake_model.answer_unscripted(PURPOSE, read)
    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_mm is None
    assert listing_job.product.longest_side_range_mm == [15, 180]
    assert ModelCall.objects.filter(purpose=body_measure.PURPOSE).count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_failed_listing_reader_records_the_failure_and_passes_on_to_photos(
    listing_job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond(
        PURPOSE, UnusableReply("No usable dimensions.", input_tokens=5, output_tokens=0)
    )
    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.product_look_status == product_look.READY
    assert listing_job.product.longest_side_mm is None
    assert any(
        notice["kind"] == "listing_size_failed" and "No usable dimensions" in notice["text"]
        for notice in listing_job.product.warnings
    )
    assert ModelCall.objects.filter(purpose=body_measure.PURPOSE).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kept_mm, page_mm", [(None, 100.0), (90.0, None)])
def test_the_listing_is_not_read_when_a_size_is_already_known(
    listing_job: Job, fake_model: FakeModel, kept_mm: float | None, page_mm: float | None
) -> None:
    listing_job.product.longest_side_mm = kept_mm
    listing_job.product.save(update_fields=["longest_side_mm"])
    fake_model.respond(product_look.PURPOSE, {**LOOK_WRITTEN, "longest_side_mm": page_mm})
    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_mm == (kept_mm or page_mm)
    assert not ModelCall.objects.filter(purpose__in=(PURPOSE, body_measure.PURPOSE)).exists()


@pytest.mark.django_db(transaction=True)
def test_a_label_persists_the_measurement_field_and_old_labels_default_to_no(
    listing_job: Job, fake_model: FakeModel
) -> None:
    first = library.library_of(listing_job)[0]
    old = library.PictureLabel.model_validate(LABELLED)
    assert not old.states_measurement
    assert "states_measurement" not in old.model_dump()

    photo = ProductPhoto.objects.create(
        product=listing_job.product,
        position=2,
        file=first.file,
        source_url="https://example.test/measurement.png",
    )

    def label(request: ModelRequest[Any]) -> dict[str, Any]:
        assert (
            request.output.model_json_schema()["properties"]["states_measurement"]["type"]
            == "boolean"
        )
        assert library.STATES_MEASUREMENT_FIELD in request.instructions
        return {**LABELLED, "kind": "chart", "option": 0, "states_measurement": True}

    fake_model.answer_unscripted("label_photo", label)
    library_items.add_kept_photos(listing_job)

    photo.refresh_from_db()
    assert photo.states_measurement
    assert library.library_of(listing_job)[-1].states_measurement
    assert not library_items.add_kept_photos(listing_job)
    assert ModelCall.objects.filter(purpose="label_photo").count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("number", "unit", "expected_mm"),
    [(2, "centimetres", 20), (2, "inches", 50.8), (2, "feet", 609.6)],
)
def test_the_listing_length_is_converted_to_millimetres(
    listing_job: Job, fake_model: FakeModel, number: float, unit: str, expected_mm: float
) -> None:
    fake_model.respond(PURPOSE, {"measurements": [_measurement(number, unit)]})
    assert listing_size.keep(listing_job, listing_job.product)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_mm == pytest.approx(expected_mm)


@pytest.mark.django_db(transaction=True)
def test_another_ad_reuses_the_listings_paid_answer_after_the_worker_stops(
    listing_job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond(PURPOSE, {"measurements": [_measurement(20, "cm")]})
    with (
        pytest.raises(WorkerStopped),
        the_worker_stops(
            post_save,
            ModelCall,
            when=lambda call: (
                call.purpose == PURPOSE and call.outcome == ModelCall.Outcome.SUCCEEDED
            ),
            after_commit=True,
        ),
    ):
        product_look.ensure(listing_job)

    product = listing_job.product
    product.refresh_from_db()
    assert product.product_look_status == product_look.READY
    assert product.longest_side_status == product_look.SIZE_PENDING
    assert product.longest_side_mm is None
    another_ad = Job.objects.create(product=product, number=2)
    product_look.ensure(another_ad)

    product.refresh_from_db()
    assert product.longest_side_mm == 200
    assert product.longest_side_status == product_look.SIZE_DONE
    [call] = ModelCall.objects.filter(purpose=PURPOSE)
    assert call.job_id == listing_job.pk


@pytest.mark.django_db(transaction=True)
def test_a_listing_call_interrupted_after_dispatch_is_skipped_without_paying_again(
    listing_job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond(PURPOSE, WorkerStopped())
    with pytest.raises(WorkerStopped):
        product_look.ensure(listing_job)

    another_ad = Job.objects.create(product=listing_job.product, number=2)
    product_look.ensure(another_ad)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_status == product_look.SIZE_DONE
    assert ModelCall.objects.filter(purpose=PURPOSE).get().outcome == ModelCall.Outcome.STARTED
    assert ModelCall.objects.filter(purpose=body_measure.PURPOSE).count() == 1
    assert any(
        notice["kind"] == "listing_size_failed"
        and "the worker stopped before the listing reader answered" in notice["text"]
        for notice in listing_job.product.warnings
    )


@pytest.mark.django_db(transaction=True)
def test_a_customer_photo_with_a_measurement_label_is_not_listing_evidence(
    listing_job: Job, fake_model: FakeModel
) -> None:
    _put_photo(listing_job, 2, 100, measured=True)
    _put_photo(listing_job, 3, 600, measured=True, customer=True)
    fake_model.respond(PURPOSE, {"measurements": [_measurement(20, "cm")]})

    assert listing_size.keep(listing_job, listing_job.product)

    [call] = ModelCall.objects.filter(purpose=PURPOSE)
    assert [image["key"] for image in call.images] == [
        listing_job.product.library.get(number=2).file
    ]
