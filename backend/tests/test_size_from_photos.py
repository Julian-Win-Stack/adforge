"""The product's size read from the shop's own photos of it worn or held (spec #1640 part 11.1):
when the page gives no size, the person measure is read the other way round on up to 8 of the
shop's photos, and the median is kept as the product's longest side. The vision calls are
faked at the gateway."""

import io
from typing import Any, Literal

import PIL.Image
import pytest

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents.models import ToolCall
from chat.models import Session
from gateway.fake import FakeModel
from gateway.gateway import charged_to
from gateway.models import ModelCall
from gateway.types import ModelRequest
from jobs import body_measure, notices, product_card, product_look, tiny_product
from jobs.library import (
    Alone,
    Kind,
    LibraryEntry,
    PagePhoto,
    PersonInPicture,
    PictureLabel,
    add_to_library,
)
from jobs.models import Job, Product

from .conftest import LOOK_WRITTEN, shop_owner
from .test_one_agent_scene_pictures import saved_plan  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

# The photos are 1000 x 1000, so a point's number is its pixel.
SIDE = 1000
# Pupils 630 px apart: 100 px a centimetre, so a product box 86 px long is 8.6 mm.
PUPILS = {"first": {"x": 100, "y": 300}, "second": {"x": 730, "y": 300}}


def worn(mm: float, **changes: Any) -> dict[str, Any]:
    """The measure's answer for a photo of an adult wearing a product `mm` millimetres long."""
    return {
        "person": "adult",
        "product_on": "neck",
        "product_box": {"left": 400, "top": 500, "right": 400 + round(mm * 10), "bottom": 540},
        "longest_side_readable": True,
        "readable_why": "the pendant lies flat to the camera",
        "pupils": PUPILS,
        "neck": None,
        "knuckles": None,
        "fingertip": None,
        "face": None,
        **changes,
    }


def photo_file(name: str) -> str:
    made = io.BytesIO()
    PIL.Image.new("RGB", (SIDE, SIDE), (200, 180, 160)).save(made, format="PNG")
    return file_store.save(name, made.getvalue())


def photo(
    number: int,
    *,
    alone: Alone = "no",
    kind: Kind = "in-use",
    person: PersonInPicture | Literal[""] = "",
) -> LibraryEntry:
    return LibraryEntry(
        number=number,
        file=photo_file(f"photo-{number}.png"),
        kind=kind,
        side="front",
        alone=alone,
        person=person,
        colour="silver",
        label="The pendant worn on a neck.",
        source=PagePhoto(photo=number),
    )


def measuring(fake_model: FakeModel, *outcomes: dict[str, Any] | BaseException) -> None:
    fake_model.respond(body_measure.PURPOSE, *outcomes)


def measured_photos(fake_model: FakeModel) -> list[str]:
    return [
        request.images[0].key
        for request in fake_model.asked
        if request.purpose == body_measure.PURPOSE
    ]


@pytest.fixture
def job(fake_model: FakeModel) -> Job:
    made = Job.start(Session.objects.create(owner=shop_owner()))
    made.product.product_name = "Silver pendant"
    made.product.save(update_fields=["product_name"])
    return made


# --- size_from_photos ---------------------------------------------------------------------------


def test_three_worn_photos_give_their_median_and_a_record_of_each(
    job: Job, fake_model: FakeModel
) -> None:
    measuring(fake_model, worn(8.6), worn(9.4), worn(9.0))
    photos = [photo(1), photo(2), photo(3)]

    read = body_measure.size_from_photos(job, photos)

    assert read is not None
    mm, record = read
    assert mm == 9.0
    assert record[0] == {
        "photo": 1,
        "person": "adult",
        "parts_px_per_cm": {"pupils": 100.0},
        "picked": "median",
        "px_per_cm": 100.0,
        "product_px": 86.0,
        "mm": 8.6,
    }
    assert [entry["mm"] for entry in record] == [8.6, 9.4, 9.0]
    assert measured_photos(fake_model) == [item.file for item in photos]


def test_two_photos_give_the_middle_of_their_sizes(job: Job, fake_model: FakeModel) -> None:
    measuring(fake_model, worn(8.6), worn(9.2))
    read = body_measure.size_from_photos(job, [photo(1), photo(2)])
    assert read is not None
    assert read[0] == 8.9


def test_hands_then_bodies_then_unlabelled_photos_are_measured_in_library_order(
    job: Job, fake_model: FakeModel
) -> None:
    ordered = [
        photo(5, person="hands only"),
        photo(8, person="hands only"),
        photo(4, person="body"),
        photo(9, person="body"),
        photo(1),
        photo(6),
    ]
    skipped = [
        photo(2, person="none"),
        photo(3, alone="yes", kind="side"),
        photo(7, kind="chart"),
    ]
    measuring(fake_model, *[worn(9.0, person="none")] * 5, worn(12.0))

    read = body_measure.size_from_photos(job, [*reversed(ordered), *skipped])

    assert read is not None
    assert measured_photos(fake_model) == [item.file for item in ordered]
    assert [entry["photo"] for entry in read[1]] == [5, 8, 4, 9, 1, 6]


def test_at_most_eight_photos_are_measured(job: Job, fake_model: FakeModel) -> None:
    photos = [photo(number, person="body") for number in range(1, 11)]
    measuring(fake_model, *[worn(9.0, person="none")] * 7, worn(12.0))

    read = body_measure.size_from_photos(job, photos)

    assert read is not None
    assert read[0] == 12.0
    assert measured_photos(fake_model) == [item.file for item in photos[:8]]


def test_measurement_stops_when_three_photos_give_a_size(job: Job, fake_model: FakeModel) -> None:
    photos = [photo(number, person="hands only") for number in range(1, 6)]
    measuring(fake_model, worn(9.0), worn(12.0), worn(15.0), worn(30.0))

    read = body_measure.size_from_photos(job, photos)

    assert read is not None
    assert read[0] == 12.0
    assert measured_photos(fake_model) == [item.file for item in photos[:3]]


def test_photos_that_give_no_size_are_recorded_with_their_reason_and_not_counted(
    job: Job, fake_model: FakeModel
) -> None:
    measuring(
        fake_model,
        worn(9.0, longest_side_readable=False, readable_why="it is side-on"),
        worn(9.0, person="none", product_on="none"),
        worn(9.0, product_box=None),
        worn(12.0),
    )

    read = body_measure.size_from_photos(job, [photo(1), photo(2), photo(3), photo(4)])

    assert read is not None
    mm, record = read
    assert mm == 12.0
    assert record[:3] == [
        {
            "photo": 1,
            "measure": "the product's longest side can't be read off this picture (it is side-on)",
        },
        {"photo": 2, "measure": "no person wears or holds the product"},
        {"photo": 3, "measure": "no product found"},
    ]


def test_no_photo_giving_a_size_gives_nothing(job: Job, fake_model: FakeModel) -> None:
    measuring(fake_model, worn(9.0, product_box=None))
    assert body_measure.size_from_photos(job, [photo(1)]) is None
    assert body_measure.size_from_photos(job, [photo(2, alone="yes", kind="side")]) is None


def test_a_failed_call_skips_its_photo_with_the_reason_and_a_notice_and_the_rest_still_count(
    job: Job, fake_model: FakeModel
) -> None:
    first = photo(1)

    def down_for_the_first(request: ModelRequest[Any]) -> dict[str, Any]:
        if request.images[0].key == first.file:
            raise OutsideServiceDown("vision is down")
        return worn(9.0)

    fake_model.answer_unscripted(body_measure.PURPOSE, down_for_the_first)

    read = body_measure.size_from_photos(job, [first, photo(2)])

    assert read is not None
    mm, record = read
    assert mm == 9.0
    assert record[0] == {"photo": 1, "measure": "the measure failed (OutsideServiceDown)"}
    product = Product.objects.get()
    assert [w["kind"] for w in product.warnings] == [notices.PERSON_MEASURE_FAILED.name]


# --- Through the look line (`product_look.ensure`) --------------------------------------------


def add_worn_photo(job: Job) -> LibraryEntry:
    label = PictureLabel(
        kind="in-use", side="front", alone="no", colour="green", label="The mug in a hand."
    )
    number = job.product.photos.count() + 1
    file = photo_file("mug-in-hand.png")
    job.product.photos.create(position=number, file=file)
    return add_to_library(job, file, label, PagePhoto(photo=number))


@pytest.mark.usefixtures("saved_plan")
def test_a_page_with_no_size_keeps_the_size_read_from_a_worn_photo(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.get()
    worn_photo = add_worn_photo(job)
    measuring(fake_model, worn(9.0))
    drawing = ToolCall.objects.create(
        session=Session.objects.get(),
        agent="producer",
        tool="draw_scene_picture",
        call_id="a-drawing",
        why="Draw scene 1.",
        arguments={},
    )

    # A drawing that waits for the look line is the ad's step; the measure is not charged to it.
    with charged_to(drawing):
        product_look.ensure(job)

    product = Product.objects.get()
    assert product.longest_side_mm == 9.0
    assert product.longest_side_from == tiny_product.FROM_PHOTOS
    assert [entry["photo"] for entry in product.longest_side_photos] == [worn_photo.number]
    assert product.longest_side_photos[0]["mm"] == 9.0
    assert measured_photos(fake_model) == [worn_photo.file]
    # Not charged to the ad's tool call, like the look line's own calls.
    [call] = ModelCall.objects.filter(purpose=body_measure.PURPOSE)
    assert call.tool_call_id is None


@pytest.mark.usefixtures("saved_plan")
def test_a_size_from_the_writer_makes_no_measure_call(fake_model: FakeModel) -> None:
    job = Job.objects.get()
    add_worn_photo(job)
    fake_model.answer_unscripted(
        product_look.PURPOSE, lambda _: {**LOOK_WRITTEN, "longest_side_mm": 100}
    )

    product_look.ensure(job)

    product = Product.objects.get()
    assert product.longest_side_mm == 100
    assert product.longest_side_from == ""
    assert product.longest_side_photos == []
    assert measured_photos(fake_model) == []


@pytest.mark.usefixtures("saved_plan")
def test_a_look_line_kept_by_someone_else_meanwhile_makes_no_measure_call(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.get()
    add_worn_photo(job)

    def ready_meanwhile(_: ModelRequest[Any]) -> dict[str, Any]:
        Product.objects.update(product_look_status=product_look.READY)
        return LOOK_WRITTEN

    fake_model.answer_unscripted(product_look.PURPOSE, ready_meanwhile)

    product_look.ensure(job)

    assert measured_photos(fake_model) == []
    assert Product.objects.get().longest_side_mm is None


@pytest.mark.usefixtures("saved_plan")
def test_a_discarded_link_clears_the_size_where_it_came_from_and_the_record(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.get()
    add_worn_photo(job)
    measuring(fake_model, worn(9.0))
    product_look.ensure(job)

    product = Product.objects.get()
    product.save(update_fields=product_look.clear(product))

    product = Product.objects.get()
    assert product.longest_side_mm is None
    assert product.longest_side_from == ""
    assert product.longest_side_photos == []


@pytest.mark.usefixtures("saved_plan")
def test_the_producer_is_told_the_size_was_read_from_the_photos(fake_model: FakeModel) -> None:
    job = Job.objects.get()
    add_worn_photo(job)
    measuring(fake_model, worn(9.0))
    product_look.ensure(job)

    told = product_card.look_for_producer(Product.objects.get())

    assert (
        "this product is about 9 mm at its longest, read from the shop's own photos of it worn "
        "(the page gives no size). The picture model draws"
    ) in told


# --- The tiny line --------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["", tiny_product.FROM_PHOTOS])
def test_the_tiny_line_names_the_photos_only_when_the_size_came_from_them(source: str) -> None:
    product = Product(product_look="A cross.", longest_side_mm=9, longest_side_from=source)
    line = tiny_product.tiny_line(product)
    plain = tiny_product.TINY_LINE.format(mm="9")
    if source:
        assert line == plain.replace(
            "at its longest.",
            "at its longest, read from the shop's own photos of it worn (the page gives no size).",
            1,
        )
    else:
        assert line == plain


def test_a_product_that_is_not_tiny_is_told_nothing_about_the_source() -> None:
    product = Product(
        product_look="A pendant.", longest_side_mm=48, longest_side_from=tiny_product.FROM_PHOTOS
    )
    assert tiny_product.tiny_line(product) == ""
