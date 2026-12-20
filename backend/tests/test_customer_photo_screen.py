"""Screen a page's customer photos with the real gateway and a fake vision answer."""

import io
from threading import Barrier, Lock
from typing import Any

import numpy as np
import pytest
from django.db import connection
from PIL import Image

from adforge import file_store
from gateway.fake import FakeModel
from gateway.types import BlockedBySafetyFilter, ModelRequest
from jobs import customer_photo_screen, notices
from jobs.models import Job, Product

pytestmark = pytest.mark.django_db(transaction=True)
PHOTO_LINK = "https://img.example/review.png"

LOOK = {
    "same_product": "yes",
    "box": [10, 10, 60, 40],
    "sharp": "yes",
    "side": "left",
    "how": "held",
    "colour": "Light Gray",
}


def _png(image: Image.Image) -> bytes:
    png = io.BytesIO()
    image.save(png, format="PNG")
    return png.getvalue()


def _flat(*, size: tuple[int, int] = (500, 400), color: str = "orange") -> bytes:
    return _png(Image.new("RGB", size, color))


def _customer(number: int) -> customer_photo_screen.CustomerPhoto:
    content = _png(Image.new("RGB", (500, 400), (100, number, 100)))
    return customer_photo_screen.CustomerPhoto(f"https://img.example/review-{number}.png", content)


def _photo_number(request: ModelRequest[Any]) -> int:
    with Image.open(io.BytesIO(request.images[0].data)) as picture:
        return picture.convert("RGB").getpixel((0, 0))[1]


@pytest.fixture
def product_photos() -> tuple[Job, list[str]]:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    shops = [
        file_store.save(f"shop-{number}.png", _flat(color=color))
        for number, color in enumerate(("white", "brown", "red", "blue"))
    ]
    return job, shops


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({}, ""),
        ({"same_product": "no"}, "different_product"),
        ({"same_product": "cant_tell"}, "uncertain_product"),
        ({"sharp": "no"}, "unsharp"),
        ({"box": [10, 10, 59.8, 40]}, "too_few_pixels"),
        ({"box": [10, 10, 10, 10]}, "too_few_pixels"),
    ],
)
def test_look_checks_product_sharpness_and_250_visible_pixels(
    product_photos: tuple[Job, list[str]],
    fake_model: FakeModel,
    answer: dict[str, Any],
    reason: str,
) -> None:
    job, shop = product_photos
    customer = _flat()

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        assert [image.label for image in request.images] == [
            "Customer's photo:",
            "Shop photo 1:",
            "Shop photo 2:",
            "Shop photo 3:",
        ]
        assert [image.key for image in request.images[1:]] == shop[:3]
        assert request.model == "gpt-6.2-sol"
        return LOOK | answer

    fake_model.answer_unscripted("screen_customer_photo", look)
    result = customer_photo_screen.screen(
        job, "Mug", shop, [customer_photo_screen.CustomerPhoto(PHOTO_LINK, customer)]
    )

    assert result.looked_at == 1
    if reason:
        assert result.passed == result.kept == 0
        assert result.photos == ()
        assert result.dropped == {reason: 1}
    else:
        assert result.passed == result.kept == 1
        assert result.dropped == {}
        (photo,) = result.photos
        assert photo.source_url == PHOTO_LINK
        assert photo.product_pixels == 250
        assert photo.look.colour == "Light Gray"
        assert file_store.read(photo.file) == customer


def test_black_bars_are_cut_before_the_look_and_its_pixel_count(
    product_photos: tuple[Job, list[str]], fake_model: FakeModel
) -> None:
    job, shop = product_photos
    letterboxed = Image.new("RGB", (400, 600), "black")
    letterboxed.paste("orange", (0, 100, 400, 500))
    photo = customer_photo_screen.CustomerPhoto(PHOTO_LINK, _png(letterboxed))

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        with Image.open(io.BytesIO(request.images[0].data)) as shown:
            assert shown.size == (400, 400)
            assert shown.getpixel((0, 0)) == (255, 165, 0)
        return LOOK | {"box": [10, 10, 20, 70]}

    fake_model.answer_unscripted("screen_customer_photo", look)
    result = customer_photo_screen.screen(job, "Mug", shop, [photo])

    assert result.dropped == {"too_few_pixels": 1}
    fake_model.answer_unscripted(
        "screen_customer_photo", lambda _: LOOK | {"box": [0, 0, 100, 100]}
    )
    # A different file also keeps the cropped version when it passes.
    letterboxed.paste("yellow", (0, 100, 400, 500))
    photo = customer_photo_screen.CustomerPhoto(PHOTO_LINK, _png(letterboxed))
    (kept,) = customer_photo_screen.screen(job, "Mug", shop, [photo]).photos
    with Image.open(io.BytesIO(file_store.read(kept.file))) as stored:
        assert stored.size == (400, 400)


def test_enlargement_does_not_count_as_real_product_pixels(
    product_photos: tuple[Job, list[str]], fake_model: FakeModel
) -> None:
    job, shop = product_photos
    source = np.random.default_rng(7).integers(0, 256, size=(110, 110), dtype=np.uint8)
    enlarged = Image.fromarray(source).resize((500, 500), Image.Resampling.BICUBIC)
    photo = customer_photo_screen.CustomerPhoto(PHOTO_LINK, _png(enlarged))
    fake_model.answer_unscripted("screen_customer_photo", lambda _: LOOK)

    result = customer_photo_screen.screen(job, "Mug", shop, [photo])

    assert result.dropped == {"too_few_pixels": 1}


def test_largest_visible_product_wins_each_group_and_page_order_breaks_ties(
    product_photos: tuple[Job, list[str]], fake_model: FakeModel
) -> None:
    job, shop = product_photos
    customer = [_customer(number) for number in range(6)]
    answers = [
        {},  # Smaller light gray.
        {"colour": "light gray", "box": [0, 0, 80, 80]},
        {"colour": "LIGHTGRAY", "box": [0, 0, 80, 80]},  # Ties with the preceding photo.
        {"colour": "Black"},
        {"side": "right"},
        {"how": "worn"},
    ]
    fake_model.answer_unscripted(
        "screen_customer_photo", lambda req: LOOK | answers[_photo_number(req)]
    )

    result = customer_photo_screen.screen(job, "Mug", shop, customer)

    assert result.looked_at == result.passed == 6
    assert result.kept == 4
    assert [photo.source_url for photo in result.photos] == [
        customer[number].source_url for number in (1, 3, 4, 5)
    ]
    assert result.dropped == {"same_group": 2}


def test_first_thirty_are_looked_at_and_twelve_largest_groups_are_kept(
    product_photos: tuple[Job, list[str]], fake_model: FakeModel
) -> None:
    job, shop = product_photos
    customer = [_customer(number) for number in range(31)]
    barrier = Barrier(8, timeout=10)
    lock = Lock()
    asked: set[int] = set()
    running = 0

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        nonlocal running
        number = _photo_number(request)
        assert not connection.in_atomic_block
        with lock:
            running += 1
            assert running <= 8
            asked.add(number)
        try:
            if number < 8:
                barrier.wait()
            if number >= 14:
                return LOOK | {"sharp": "no"}
            return LOOK | {"colour": str(number), "box": [0, 0, 50 + number, 50]}
        finally:
            with lock:
                running -= 1

    fake_model.answer_unscripted("screen_customer_photo", look)
    result = customer_photo_screen.screen(job, "Mug", shop, customer)

    assert asked == set(range(30))
    assert result.looked_at == 30
    assert result.passed == 14
    assert result.kept == 12
    assert [photo.source_url for photo in result.photos] == [
        photo.source_url for photo in customer[2:14]
    ]
    assert result.dropped == {"over_look_limit": 1, "over_keep_limit": 2, "unsharp": 16}


def test_unanswered_look_is_reported_and_the_same_file_is_paid_for_once(
    product_photos: tuple[Job, list[str]], fake_model: FakeModel
) -> None:
    job, shop = product_photos
    customer = [_customer(number) for number in range(3)]

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        number = _photo_number(request)
        if number == 0:
            raise BlockedBySafetyFilter("the customer photo was refused")
        if number == 1:
            return LOOK | {"box": [70, 30, 10, 60]}
        return LOOK

    fake_model.answer_unscripted("screen_customer_photo", look)
    first = customer_photo_screen.screen(job, "Mug", shop, customer)
    job.refresh_from_db()
    assert first.kept == 1
    assert first.dropped == {"unanswered": 2}
    assert [notice["kind"] for notice in job.ad_warnings] == [
        notices.CUSTOMER_PHOTO_LOOK_UNANSWERED.name
    ] * 2

    another_ad = Job.objects.create(product=job.product, number=2)
    duplicate = customer_photo_screen.CustomerPhoto(
        "https://moved.example/same.png", customer[2].content
    )
    second = customer_photo_screen.screen(another_ad, "Mug", shop, [*customer, duplicate])

    assert len(fake_model.asked) == 3
    assert second.photos == first.photos
    assert second.dropped == {"unanswered": 2, "same_group": 1}


def test_no_shop_photos_or_unreadable_customers_make_no_vision_call(
    product_photos: tuple[Job, list[str]], fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, shop = product_photos
    customer = _customer(0)
    assert customer_photo_screen.screen(job, "Mug", [], [customer]).dropped == {"no_shop_photos": 1}

    monkeypatch.setattr("jobs.page.MAX_PHOTO_BYTES", len(customer.content) - 1)
    broken = customer_photo_screen.CustomerPhoto(PHOTO_LINK, b"not an image")
    result = customer_photo_screen.screen(job, "Mug", shop, [customer, broken])

    assert result.looked_at == result.passed == result.kept == 0
    assert result.dropped == {"oversized": 1, "unreadable": 1}
    assert not fake_model.asked
    assert [notice["kind"] for notice in job.ad_warnings] == [
        notices.CUSTOMER_PHOTO_UNREADABLE.name
    ] * 2
