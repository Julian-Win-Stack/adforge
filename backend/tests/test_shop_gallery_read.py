"""A page read takes the shop's own gallery list and keeps every photo in it, each labelled
from its own file, and still never a buyer's review photo (#1689). The shop, its product
record and Firecrawl are served from a local web server; the models are faked."""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs.library import library_of
from jobs.models import Job

from .conftest import (
    LABELLED,
    READABLE,
    SHAMPOO_PHOTO_PATH,
    FakeFirecrawl,
    photo,
    recorded,
    shampoo_picked,
)
from .test_producer_page import (
    SPLASH_PATH,
    read_page_result,
    reading,
    serve_the_other_photos,
)
from .test_producer_page_media import hidden_picture, mark, marks_of

# The two gallery photos the page's screenshot never draws: only the shop's list names them.
LID_PATH = "/cdn/shop/files/box-lid-closed.jpg"
BACK_PATH = "/cdn/shop/files/box-back.jpg"
LID, BACK = photo(31, 900, 900), photo(32, 900, 900)
# A photo only Firecrawl's record names.
CARD_PATH = "/cdn/shop/files/box-gift-card.jpg"
SHOP_LIST = [SHAMPOO_PHOTO_PATH, SPLASH_PATH, LID_PATH, BACK_PATH]


@pytest.fixture
def shop_lists_four_photos(httpserver: HTTPServer, firecrawl: FakeFirecrawl) -> None:
    """The shop's record names four gallery photos; the screenshot draws two of them (I8 and
    I10) and Firecrawl's record names one (R1, I8's photo)."""
    serve_the_other_photos(httpserver)
    httpserver.expect_request(LID_PATH).respond_with_data(LID, content_type="image/jpeg")
    httpserver.expect_request(BACK_PATH).respond_with_data(BACK, content_type="image/jpeg")
    firecrawl.shop_records["detox-shampoo"] = {"title": "Detox Shampoo", "images": SHOP_LIST}
    record = firecrawl.product["data"]["product"]
    record["images"] = [variant["images"][0] for variant in record["variants"]][:1]
    record["variants"] = []


def picked_with_records(record_images: list[int], **more: Any) -> dict[str, Any]:
    """The picker's answer: I8 and I10 picked, `record_images` kept, R1 a copy of I8 and R2
    of I10."""
    answer = shampoo_picked(
        {"gallery_images": [8, 10], "record_images": record_images, **more},
        copies=[["I8", "R1"], ["I10", "R2"]],
    )
    return answer


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read", "shop_lists_four_photos")
def test_every_photo_of_the_shops_own_list_is_kept_in_its_order_and_labelled_from_its_file(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", picked_with_records([1, 2, 3, 4]))

    say(f"Make an ad for {shampoo_page_url}")

    shop = firecrawl.shop
    job = Job.objects.get()
    assert [photo.source_url for photo in job.product.photos.order_by("position")] == [
        f"{shop}{path}" for path in SHOP_LIST
    ]
    # The page's own copies were merged into the shop list's photos.
    splash = job.product.photos.get(source_url=f"{shop}{SPLASH_PATH}")
    assert f"{shop}{SPLASH_PATH}?v=1782764654" in splash.copy_links
    # The picker was shown all four as official photos.
    (picker,) = ModelCall.objects.filter(purpose="pick_photos")
    assert [line.split(": ")[0] for line in picker.handoff["official_photos"].splitlines()] == [
        "R1",
        "R2",
        "R3",
        "R4",
    ]
    # Every kept photo is labelled by the labelling call from its own file.
    assert [item.label for item in library_of(job)] == [LABELLED["label"]] * 4
    assert ModelCall.objects.filter(purpose="label_photo").count() == 4
    # Firecrawl's record was not used, so neither of its notices is told.
    told = " ".join(text for _, text in recorded(api, session_id))
    assert "Firecrawl couldn't get the shop's record" not in told
    assert "Firecrawl found no record of the product" not in told
    assert read_page_result().endswith("Kept 4 product photos.")


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read", "shop_lists_four_photos")
def test_official_photos_are_kept_when_the_picker_keeps_none_of_them(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", picked_with_records([]))

    say(f"Make an ad for {shampoo_page_url}")

    shop = firecrawl.shop
    assert [photo.source_url for photo in Job.objects.get().product.photos.all()] == [
        f"{shop}{path}" for path in SHOP_LIST
    ]
    # The official photos the picker gave no fields are labelled from their files, and no
    # notice names them as kept without fields.
    told = " ".join(text for _, text in recorded(api, session_id))
    assert "without usable fields" not in told


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read", "shop_lists_four_photos")
def test_a_firecrawl_record_photo_the_shops_list_doesnt_name_is_kept_after_the_list(
    httpserver: HTTPServer,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    shop = firecrawl.shop
    firecrawl.product["data"]["product"]["images"].append(f"{shop}{CARD_PATH}")
    httpserver.expect_request(CARD_PATH).respond_with_data(
        photo(33, 900, 900), content_type="image/jpeg"
    )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", picked_with_records([1, 2, 3, 4, 5]))

    say(f"Make an ad for {shampoo_page_url}")

    assert [photo.source_url for photo in Job.objects.get().product.photos.all()] == [
        *(f"{shop}{path}" for path in SHOP_LIST),
        f"{shop}{CARD_PATH}",
    ]
    (picker,) = ModelCall.objects.filter(purpose="pick_photos")
    assert picker.handoff["official_photos"].splitlines()[-1].startswith(f"R5: {shop}{CARD_PATH}")


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read", "shop_lists_four_photos")
def test_a_review_photo_is_never_kept_and_neither_is_an_official_photo_shown_only_in_reviews(
    httpserver: HTTPServer,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    shop = firecrawl.shop
    # Two buyer photos in the reviews: one is the file the shop's list names as R4.
    marks = marks_of(firecrawl)
    marks["imgs"] += [
        hidden_picture(firecrawl, 40, src=f"{shop}{BACK_PATH}", shown=True),
        hidden_picture(firecrawl, 41, shown=True),
    ]
    mark(firecrawl, marks)
    httpserver.expect_request("/cdn/hidden/41.png").respond_with_data(
        photo(41), content_type="image/png"
    )
    answer = picked_with_records([1, 2, 3, 4], more_images=[41])
    in_reviews = {"copy_group": 9, "place": "reviews", "label": "A buyer's photo."}
    # The picker marks only the buyer photos as reviews: R4 is dropped for its file alone.
    answer["pictures"] = [
        *answer["pictures"],
        *({**answer["pictures"][0], **in_reviews, "picture": m} for m in ("I40", "I41")),
    ]
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", answer)

    say(f"Make an ad for {shampoo_page_url}")

    assert [photo.source_url for photo in Job.objects.get().product.photos.all()] == [
        f"{shop}{SHAMPOO_PHOTO_PATH}",
        f"{shop}{SPLASH_PATH}",
        f"{shop}{LID_PATH}",
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_with_no_list_from_the_shop_firecrawls_record_and_notice_stand(
    api: APIClient,
    httpserver: HTTPServer,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    serve_the_other_photos(httpserver)
    firecrawl.gives_no_shop_list()
    firecrawl.answers_first(400, "Product extraction failed", call="product")
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 10, 16]}))

    say(f"Make an ad for {shampoo_page_url}")

    shop = firecrawl.shop
    # The shop's record was asked for and answered 404: the read is as without a list.
    assert [entry.path for entry, _ in httpserver.log].count("/products/detox-shampoo.js") == 1
    assert [photo.source_url for photo in Job.objects.get().product.photos.all()] == [
        f"{shop}{SHAMPOO_PHOTO_PATH}?v=1783623478",
        f"{shop}{SPLASH_PATH}?v=1782764654",
    ]
    told = " ".join(text for _, text in recorded(api, session_id))
    assert "Firecrawl couldn't get the shop's record of the product" in told
