"""Rough measurements from the shop's photos and the separate text-only guess."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents import page_customer_photos
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import ModelRequestFailed
from jobs import body_measure, drawn_size, notices, product_look, rough_product_size, tiny_product
from jobs.library import CustomerPhoto, PictureLabel, add_to_library
from jobs.models import Job, PageCustomerPhotoRun

from . import test_listing_size
from .conftest import LOOK_WRITTEN, WorkerStopped, recorded
from .test_size_from_photos import photo, worn

listing_job = test_listing_size.listing_job

BESIDE = "measure_product_beside"
GUESS = "guess_product_size"


def beside(mm: float, **changes: Any) -> dict[str, Any]:
    return {**worn(mm), "ruler": "person", "same_distance": True, "thing": None, **changes}


@pytest.mark.django_db(transaction=True)
def test_the_rough_size_is_kept_and_used_before_a_text_guess(
    listing_job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond(BESIDE, beside(12))

    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_mm == 12
    assert listing_job.product.longest_side_from == "beside"
    assert listing_job.product.longest_side_photos[0]["photo"] == 1
    assert listing_job.product.longest_side_guess_mm is None
    assert drawn_size.product_mm(listing_job) == 12
    assert tiny_product.is_tiny(listing_job.product)
    assert "measured roughly against a person or a thing beside the product" in (
        tiny_product.tiny_line(listing_job.product)
    )
    calls = ModelCall.objects.filter(purpose__in=[body_measure.PURPOSE, BESIDE, GUESS])
    assert list(calls.values_list("purpose", flat=True)) == [body_measure.PURPOSE, BESIDE]
    assert not calls.exclude(tool_call=None).exists()


@pytest.mark.django_db(transaction=True)
def test_the_guess_carries_the_listing_range_and_cannot_size_a_picture(
    listing_job: Job, fake_model: FakeModel
) -> None:
    listing_job.product.longest_side_range_mm = [15, 22]
    listing_job.product.save(update_fields=["longest_side_range_mm"])
    fake_model.respond(
        "read_listing_size",
        {
            "measurements": [
                {
                    "words": f"{width} mm",
                    "number": width,
                    "unit": "mm",
                    "part": "main piece",
                    "where": "an option name",
                    "buyer_picked": True,
                    "width_mm": None,
                }
                for width in (15, 22)
            ]
        },
    )
    fake_model.respond(GUESS, {"longest_side_mm": 18})

    product_look.ensure(listing_job)
    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_guess_mm == 18
    assert listing_job.product.longest_side_mm is None
    assert drawn_size.product_mm(listing_job) is None
    assert not tiny_product.is_tiny(listing_job.product)
    [call] = ModelCall.objects.filter(purpose=GUESS)
    assert call.handoff == {
        "product_name": "Name on the Product card",
        "product_url": "https://example.test/product",
        "page_text": "The product is available in two finishes.",
        "buyer_sizes_mm": [15.0, 22.0],
    }
    assert call.tool_call_id is None


@pytest.mark.django_db(transaction=True)
def test_a_page_size_needs_neither_the_rough_measure_nor_a_guess(
    listing_job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond(product_look.PURPOSE, {**LOOK_WRITTEN, "longest_side_mm": 70})

    product_look.ensure(listing_job)

    assert not ModelCall.objects.filter(purpose__in=[body_measure.PURPOSE, BESIDE, GUESS]).exists()


@pytest.mark.django_db
def test_the_beside_measure_starts_with_the_worn_order_and_tries_at_most_eight(
    listing_job: Job, fake_model: FakeModel
) -> None:

    hand = photo(9, person="hands only")
    body = photo(6, person="body")
    rest = [photo(n, person="none") for n in (1, 2, 3, 4, 5, 7, 8)]
    fake_model.respond(
        BESIDE,
        beside(12),
        beside(54, same_distance=False),
        beside(50, longest_side_readable=False),
        beside(50, ruler="thing", thing=None),
        beside(18),
        *[beside(57, ruler="none")] * 3,
    )

    result = rough_product_size.size_from_photos(listing_job, [*rest, body, hand])

    assert result is not None
    size, attempts = result
    assert size == 15
    assert [record["photo"] for record in attempts] == [9, 6, 1, 2, 3, 4, 5, 7]
    assert [record["mm"] for record in attempts if "mm" in record] == [12, 18]


@pytest.mark.django_db
def test_a_thing_counts_only_when_it_has_a_usual_size(
    listing_job: Job, fake_model: FakeModel
) -> None:
    thing = {
        "name": "table",
        "has_usual_size": True,
        "usual_cm": 50,
        "ends": {"first": {"x": 100, "y": 300}, "second": {"x": 600, "y": 300}},
    }
    fake_model.respond(
        BESIDE,
        beside(12, ruler="thing", thing={**thing, "name": "vase", "has_usual_size": False}),
        beside(12, ruler="thing", thing=thing),
    )

    result = rough_product_size.size_from_photos(listing_job, [photo(1), photo(2)])

    assert result == (
        120,
        [
            {"photo": 1, "measure": "no everyday thing with a usual size was measured"},
            {
                "photo": 2,
                "ruler": "table",
                "usual_cm": 50,
                "px_per_cm": 10,
                "product_px": 120,
                "mm": 120,
            },
        ],
    )


@pytest.mark.django_db(transaction=True)
def test_failed_measures_and_guess_leave_the_look_available(
    listing_job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond(BESIDE, OutsideServiceDown("vision down"))
    fake_model.respond(GUESS, OutsideServiceDown("text down"))

    assert product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_mm is None
    assert listing_job.product.longest_side_guess_mm is None
    assert {"beside_size_failed", "product_size_guess_failed"} <= {
        notice["kind"] for notice in listing_job.product.warnings
    }


@pytest.mark.parametrize(
    "answer",
    [
        beside(12, product_box={"left": 80, "top": 400, "right": 40, "bottom": 440}),
        beside(12, product_box={"left": 400, "top": 400, "right": 1001, "bottom": 440}),
        beside(12, pupils={"first": {"x": -1, "y": 300}, "second": {"x": 730, "y": 300}}),
        beside(
            12,
            ruler="thing",
            thing={
                "name": "table",
                "has_usual_size": True,
                "usual_cm": 50,
                "ends": {"first": {"x": 0, "y": -1}, "second": {"x": 750, "y": 300}},
            },
        ),
        beside(
            12,
            ruler="thing",
            product_box={"left": 400, "top": 500, "right": 401, "bottom": 501},
            thing={
                "name": "phone",
                "has_usual_size": True,
                "usual_cm": 1,
                "ends": {"first": {"x": 0, "y": 300}, "second": {"x": 750, "y": 300}},
            },
        ),
    ],
    ids=["inverted box", "off-frame box", "person endpoint", "thing endpoint", "rounds to zero"],
)
@pytest.mark.django_db
def test_a_measure_needs_valid_geometry_and_a_positive_size(
    listing_job: Job, fake_model: FakeModel, answer: dict[str, Any]
) -> None:
    fake_model.respond(BESIDE, answer)
    assert rough_product_size.size_from_photos(listing_job, [photo(1)]) is None


@pytest.mark.django_db(transaction=True)
def test_an_empty_text_guess_posts_a_notice_and_keeps_no_size(
    listing_job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond(GUESS, {"longest_side_mm": None})

    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_guess_mm is None
    assert listing_job.product.longest_side_mm is None
    assert any(
        notice["kind"] == "product_size_guess_failed" for notice in listing_job.product.warnings
    )


@pytest.mark.parametrize("interrupted", [BESIDE, GUESS])
@pytest.mark.django_db(transaction=True)
def test_an_interrupted_call_is_not_paid_for_again_when_resumed_from_another_ad(
    listing_job: Job, fake_model: FakeModel, interrupted: str
) -> None:
    fake_model.respond(interrupted, WorkerStopped())
    if interrupted == BESIDE:
        fake_model.respond(GUESS, {"longest_side_mm": 34})
    with pytest.raises(WorkerStopped):
        product_look.ensure(listing_job)

    listing_job.product.product_name = "Corrected product name"
    listing_job.product.page_text = "Corrected page text"
    listing_job.product.save(update_fields=["product_name", "page_text"])
    another_ad = Job.objects.create(product=listing_job.product, number=2)
    product_look.ensure(another_ad)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_status == product_look.SIZE_DONE
    assert listing_job.product.longest_side_mm is None
    assert listing_job.product.longest_side_guess_mm == (34 if interrupted == BESIDE else None)
    assert ModelCall.objects.get(purpose=interrupted).outcome == ModelCall.Outcome.STARTED
    kind = "beside_size_failed" if interrupted == BESIDE else "product_size_guess_failed"
    assert any(
        notice["kind"] == kind and "the worker stopped" in notice["text"]
        for notice in listing_job.product.warnings
    )


def _customer_size_photo(job: Job) -> str:
    candidate = photo(2, person="hands only")
    add_to_library(
        job,
        candidate.file,
        PictureLabel.model_validate(candidate.model_dump(include=set(PictureLabel.model_fields))),
        CustomerPhoto(photo=2),
        check_on_screen=False,
    )
    return candidate.file


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("worn_first", "shop_succeeds"),
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_the_size_steps_try_shop_photos_before_customer_photos(
    listing_job: Job,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    worn_first: bool,
    shop_succeeds: bool,
) -> None:
    listing_job.session_id = session_id
    listing_job.save(update_fields=["session"])
    product = listing_job.product
    product.session_id = session_id
    product.save(update_fields=["session"])
    if worn_first and shop_succeeds:
        PageCustomerPhotoRun.objects.create(
            job=listing_job,
            product=product,
            page_key=product.page_html_key,
            product_name=product.product_name,
            urls=["https://example.test/review.jpg"],
        )
    shop = listing_job.product.library.get().file
    customer = _customer_size_photo(listing_job)
    no_measure = worn(12, longest_side_readable=False)
    if worn_first:
        fake_model.respond(
            body_measure.PURPOSE, worn(12) if shop_succeeds else no_measure, worn(12)
        )
        use = body_measure.PURPOSE
    else:
        fake_model.respond(body_measure.PURPOSE, no_measure, no_measure)
        fake_model.respond(
            BESIDE, beside(12) if shop_succeeds else beside(12, ruler="none"), beside(12)
        )
        use = BESIDE

    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_mm == 12
    assert listing_job.product.longest_side_from == ("photos" if worn_first else "beside")
    assert [
        call.images[0]["key"] for call in ModelCall.objects.filter(purpose=use).order_by("pk")
    ] == ([shop] if shop_succeeds else [shop, customer])
    wording = (
        tiny_product.FROM_CUSTOMER_PHOTOS_WORDS
        if worn_first
        else tiny_product.FROM_CUSTOMER_BESIDE_WORDS
    )
    assert (wording in tiny_product.size_line(listing_job.product)) is not shop_succeeds
    assert (
        bool(recorded(api, session_id, kind=notices.CUSTOMER_PHOTO_SIZE_SOURCE.name))
        is not shop_succeeds
    )


@pytest.mark.django_db(transaction=True)
def test_a_photo_measure_interrupted_by_a_stopped_worker_isnt_paid_for_again(
    listing_job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond(body_measure.PURPOSE, WorkerStopped())
    with pytest.raises(WorkerStopped):
        product_look.ensure(listing_job)

    product_look.ensure(listing_job)

    listing_job.product.refresh_from_db()
    assert listing_job.product.longest_side_status == product_look.SIZE_DONE
    [call] = ModelCall.objects.filter(purpose=body_measure.PURPOSE)
    assert call.outcome == ModelCall.Outcome.STARTED


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("failed_call", [False, True])
def test_size_can_resume_when_customer_photos_arrive_after_the_look_line(
    listing_job: Job, fake_model: FakeModel, failed_call: bool
) -> None:
    product = listing_job.product
    run = PageCustomerPhotoRun.objects.create(
        product=product,
        job=listing_job,
        page_key=product.page_html_key,
        product_name=product.product_name,
        urls=["https://example.test/review.jpg"],
    )
    fake_model.respond(
        body_measure.PURPOSE,
        ModelRequestFailed("no answer") if failed_call else worn(12, longest_side_readable=False),
        worn(12),
    )

    product_look.ensure(listing_job)

    product.refresh_from_db()
    assert product.product_look_status == product_look.READY
    assert product.longest_side_status == product_look.SIZE_PENDING
    assert product.longest_side_mm is None
    assert ModelCall.objects.filter(purpose=body_measure.PURPOSE).count() == 1

    customer = _customer_size_photo(listing_job)
    # Run the completion callback through the public worker seam. This fixture has no
    # downloaded shop ProductPhoto rows, so no reviewer files are requested.
    page_customer_photos.run(run.pk)

    product.refresh_from_db()
    assert product.longest_side_status == product_look.SIZE_DONE
    assert product.longest_side_mm == 12
    assert [
        call.images[0]["key"]
        for call in ModelCall.objects.filter(purpose=body_measure.PURPOSE).order_by("pk")
    ] == [product.library.get(number=1).file, customer]
