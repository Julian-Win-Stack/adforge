"""Pick one real reference for a wrong product part."""

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel
from gateway.types import ModelRequestFailed
from jobs import part_photos
from jobs.library import CustomerPhoto, LibraryEntry, OwnerPhoto, PagePhoto, TrueCrop, entry
from jobs.models import Job, Product

from .conftest import photo, recorded


@pytest.mark.django_db
def test_the_only_photo_on_the_owner_message_is_used_as_sent(session_id: str) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.objects.create(session=session, product=Product.objects.create(product_name="Mug"))
    message = Message.objects.create(session=session, role=Message.Role.USER, seq=1)
    original = file_store.save("owner.png", photo(1))
    message.attachments.create(kind=Attachment.Kind.PICTURE, file=original, position=1)

    one = part_photos.pick(job, "wrong.png", "handle", message)
    again = part_photos.pick(job, "wrong.png", "handle", message)

    assert one is not None and one == again
    assert one.file == original and one.source == OwnerPhoto(
        original=original, correction_only=True
    )
    assert job.product.library.get().number == one.number
    assert not job.model_calls.exists()


@pytest.mark.django_db
def test_the_pick_uses_all_shop_photos_of_the_ads_option_and_colour(fake_model: FakeModel) -> None:
    job = Job.objects.create(
        product=Product.objects.create(product_name="Mug", product_options=["large", "small"]),
        product_option="large",
        product_colour="green",
    )
    available = {
        number: _shop_photo(job, number, alone="no" if number == 1 else "yes")
        for number in range(1, 16)
    }
    _shop_photo(job, 16, option="small")
    _shop_photo(job, 17, colour="pink")
    crop = entry(
        job.product.library.create(
            number=18,
            source=TrueCrop(of=1).model_dump(),
            file=file_store.save("crop.png", photo(18)),
            kind="side",
            side="front",
            colour="green",
            alone="yes",
            label="The mug cropped away from a person.",
        )
    )
    picture = file_store.save("wrong.png", photo(0))
    fake_model.respond("pick_part_photo", {"number": 15})

    assert part_photos.pick(job, picture, "handle") == available[15]
    assert part_photos.pick(job, picture, "handle") == available[15]

    asked = job.model_calls.get(purpose="pick_part_photo")
    assert asked.images == [
        {"key": picture, "label": part_photos.SHOT_LABEL},
        {"key": crop.file, "label": part_photos.LIBRARY_LABEL.format(number=1)},
        *(
            {
                "key": available[number].file,
                "label": part_photos.LIBRARY_LABEL.format(number=number),
            }
            for number in range(2, 16)
        ),
    ]
    assert asked.handoff["part"] == "handle"


@pytest.mark.django_db
def test_the_pick_uses_only_the_photos_attached_to_the_filed_message(
    session_id: str, fake_model: FakeModel
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.objects.create(session=session, product=Product.objects.create(product_name="Mug"))
    shop = _shop_photo(job, 1)
    prior = Message.objects.create(session=session, role=Message.Role.USER, seq=1)
    prior.attachments.create(kind=Attachment.Kind.PICTURE, file="prior.png", position=1)
    message = Message.objects.create(session=session, role=Message.Role.USER, seq=2)
    files = [file_store.save(f"owner-{index}.png", photo(index)) for index in (1, 2)]
    for position, file in enumerate(files, 1):
        message.attachments.create(kind=Attachment.Kind.PICTURE, file=file, position=position)
    message.attachments.create(kind=Attachment.Kind.VIDEO, file="clip.mp4", position=3)
    picture = file_store.save("wrong.png", photo(0))
    fake_model.respond("pick_part_photo", {"number": 3}, {"number": 1})

    picked = part_photos.pick(job, picture, "handle", message)

    assert picked is not None and picked.file == files[1] and picked.number == 3
    call = job.model_calls.get(purpose="pick_part_photo")
    assert call.images == [
        {"key": picture, "label": part_photos.SHOT_LABEL},
        {"key": files[0], "label": part_photos.LIBRARY_LABEL.format(number=2)},
        {"key": files[1], "label": part_photos.LIBRARY_LABEL.format(number=3)},
    ]

    assert part_photos.pick(job, picture, "handle") == shop
    shop_call = job.model_calls.filter(purpose="pick_part_photo").last()
    assert shop_call is not None
    assert shop_call.images == [
        {"key": picture, "label": part_photos.SHOT_LABEL},
        {"key": shop.file, "label": part_photos.LIBRARY_LABEL.format(number=1)},
    ]


@pytest.mark.django_db
def test_a_retried_pick_reuses_the_photo_the_model_saw(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    original = _shop_photo(job, 1, alone="no")
    picture = file_store.save("wrong.png", photo(0))
    fake_model.respond("pick_part_photo", {"number": 1})

    assert part_photos.pick(job, picture, "handle") == original
    job.product.library.create(
        number=2,
        source=TrueCrop(of=1).model_dump(),
        file=file_store.save("later-crop.png", photo(2)),
        kind="side",
        side="front",
        colour="green",
        alone="yes",
        label="A later close crop of the mug.",
    )
    _missing_photo_needing_crop(job, 3)

    assert part_photos.pick(job, picture, "handle") == original
    assert job.model_calls.filter(purpose="pick_part_photo").count() == 1


@pytest.mark.django_db
def test_an_unreadable_photo_during_preparation_records_a_pick_failure(
    session_id: str, api: APIClient, fake_model: FakeModel
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.objects.create(session=session, product=Product.objects.create(product_name="Mug"))
    _missing_photo_needing_crop(job, 1)
    picture = file_store.save("wrong.png", photo(0))

    assert part_photos.pick(job, picture, "handle") is None

    assert not job.model_calls.filter(purpose="pick_part_photo").exists()
    assert len(recorded(api, session_id, kind="part_photo_pick_failed")) == 1


def _missing_photo_needing_crop(job: Job, number: int) -> None:
    missing = _shop_photo(job, number, alone="no")
    file_store.delete(missing.file)
    job.product.side_photos = {
        "answer": {
            "sides": [],
            "boxes": [{"photo": number, "box": {"left": 0, "top": 0, "right": 1, "bottom": 1}}],
            "left_out": [],
        }
    }
    job.product.save(update_fields=["side_photos"])


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("result", "notice"),
    [
        ({"number": None}, "part_photo_not_found"),
        ({"number": 987}, "part_photo_pick_failed"),
        (ModelRequestFailed("vision unavailable"), "part_photo_pick_failed"),
    ],
)
def test_an_unavailable_pick_returns_none_and_is_recorded_without_a_second_send(
    result: dict[str, int | None] | Exception,
    notice: str,
    session_id: str,
    api: APIClient,
    fake_model: FakeModel,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.objects.create(session=session, product=Product.objects.create(product_name="Mug"))
    _shop_photo(job, 1)
    picture = file_store.save("wrong.png", photo(0))
    fake_model.respond("pick_part_photo", result)

    assert part_photos.pick(job, picture, "handle") is None
    assert part_photos.pick(job, picture, "handle") is None

    assert job.model_calls.filter(purpose="pick_part_photo").count() == 1
    assert len(recorded(api, session_id, kind=notice)) == 1


def _shop_photo(
    job: Job, number: int, *, option: str = "large", colour: str = "green", alone: str = "yes"
) -> LibraryEntry:
    return entry(
        job.product.library.create(
            number=number,
            source=PagePhoto(photo=number).model_dump(),
            file=file_store.save(f"photo-{number}.png", photo(number)),
            kind="side",
            side="front",
            colour=colour,
            alone=alone,
            label="The front of the mug.",
            option=option,
        )
    )


@pytest.mark.django_db
@pytest.mark.parametrize("shop_answer", [1, None])
def test_the_part_picker_asks_customers_only_after_a_shop_no_match(
    session_id: str,
    api: APIClient,
    fake_model: FakeModel,
    settings: Settings,
    shop_answer: int | None,
) -> None:
    job = Job.objects.create(
        session=Session.objects.get(pk=session_id),
        product=Product.objects.create(product_name="Mug"),
    )
    shop = _shop_photo(job, 1)
    customer = entry(
        job.product.library.create(
            number=2,
            source=CustomerPhoto(photo=2).model_dump(),
            file=file_store.save("customer.png", photo(2)),
            kind="side",
            side="front",
            colour="green",
            alone="yes",
            label="The mug in a customer review.",
        )
    )
    shot = file_store.save("wrong.png", photo(0))
    fake_model.respond(part_photos.PURPOSE, {"number": shop_answer}, {"number": 2})

    assert part_photos.pick(job, shot, "handle") == (customer if shop_answer is None else shop)
    assert part_photos.pick(job, shot, "handle") == (customer if shop_answer is None else shop)
    assert [
        [image["key"] for image in call.images]
        for call in job.model_calls.filter(purpose=part_photos.PURPOSE).order_by("pk")
    ] == (
        [[shot, shop.file], [shot, customer.file]] if shop_answer is None else [[shot, shop.file]]
    )
    assert bool(recorded(api, session_id, kind="customer_photo_part_source")) is (
        shop_answer is None
    )

    if shop_answer is None:
        settings.CUSTOMER_PHOTOS = False
        assert part_photos.pick(job, shot, "handle") is None
        assert job.model_calls.filter(purpose=part_photos.PURPOSE).count() == 2
