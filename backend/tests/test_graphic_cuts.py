"""Collect the real photos inside a shop's page graphics."""

import io
from typing import Any

import pytest
from PIL import Image
from pytest_django import Settings

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents.one_agent_pictures import UseShopPhoto
from gateway.fake import FakeModel
from gateway.types import ModelRequest
from jobs import graphic_cuts
from jobs.as_the_product import has_face
from jobs.library import library_of
from jobs.library_items import add_kept_photos, came_from, is_original_shop_photo, label_photo
from jobs.models import Job, Product, ProductPhoto, Scene
from jobs.notices import warnings_for_ad

from .conftest import LABELLED, handoffs, photo

pytestmark = pytest.mark.django_db


@pytest.fixture
def job() -> Job:
    return Job.objects.create(product=Product.objects.create(product_url="https://shop.example/p"))


def add_page_picture(job: Job, data: bytes, *, has_words: bool = True) -> ProductPhoto:
    number = job.product.photos.count() + 1
    return ProductPhoto.objects.create(
        product=job.product,
        position=number,
        file=file_store.save(f"jobs/{job.pk}/page-{number}.png", data),
        source_url=f"https://shop.example/photo-{number}.png",
        kind="in-use",
        side="front",
        alone="no",
        colour="amber",
        printed_text="a few large words" if has_words else "none",
        label="The amber bottle in use.",
    )


def box(
    x0: float, y0: float, x1: float, y1: float, *, face: bool = False
) -> dict[str, float | bool]:
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "has_face": face}


def test_adds_and_labels_a_crop_of_the_original_pixels(job: Job, fake_model: FakeModel) -> None:
    source = add_page_picture(job, photo(1, 800, 600))
    fake_model.answer_unscripted("cut_graphic", lambda _: {"photos": [box(25, 25, 75, 75)]})

    add_kept_photos(job)

    graphic, crop = library_of(job)
    assert is_original_shop_photo(crop)
    assert came_from(crop.source) == "a photo cut out of page picture 1"
    assert crop.source.model_dump() == {
        "came_from": "graphic_cut",
        "of": graphic.number,
        "has_face": False,
    }
    assert crop.label == LABELLED["label"]
    assert UseShopPhoto(scene=1, library_item=crop.number).photo(Scene(job=job, number=1)) == crop
    assert len(handoffs("label_photo")) == 1
    assert [
        notice["text"] for notice in warnings_for_ad(job) if notice["kind"] == "graphic_cuts_made"
    ] == ["Page picture 1 gave 1 kept as library pictures 2 and 0 dropped."]
    with (
        Image.open(io.BytesIO(file_store.read(source.file))) as original,
        Image.open(io.BytesIO(file_store.read(crop.file))) as saved,
    ):
        assert saved.size == (400, 300)
        assert saved.tobytes() == original.crop((200, 150, 600, 450)).tobytes()

    assert add_kept_photos(job) == []
    assert len(handoffs("cut_graphic")) == 1


def test_skips_a_narrow_crop_and_keeps_only_the_larger_overlapping_box(
    job: Job, fake_model: FakeModel
) -> None:
    add_page_picture(job, photo(2, 1000, 500))
    fake_model.respond(
        "cut_graphic",
        {"photos": [box(5, 0, 45, 60), box(0, 0, 50, 80), box(60, 0, 99.9, 100)]},
    )

    original, crop = add_kept_photos(job)

    assert original.source.came_from == "page_photo"
    with Image.open(io.BytesIO(file_store.read(crop.file))) as saved:
        assert saved.size == (500, 400)


def test_leaves_out_a_copy_the_library_has_at_a_larger_size(
    job: Job, fake_model: FakeModel
) -> None:
    add_page_picture(job, photo(3, 800, 800), has_words=False)
    add_page_picture(job, photo(3, 600, 600))
    fake_model.respond("cut_graphic", {"photos": [box(0, 0, 100, 100)]})

    assert all(item.source.came_from == "page_photo" for item in add_kept_photos(job))
    assert len(handoffs("cut_graphic")) == 1
    assert any(
        warning["text"]
        == (
            "Page picture 2 gave 0 kept and 1 dropped "
            "(1 a copy already in the library at least as large)."
        )
        for warning in warnings_for_ad(job)
        if warning["kind"] == "graphic_cuts_made"
    )


def test_keeps_at_most_twelve_cuts_across_page_reads(job: Job, fake_model: FakeModel) -> None:
    for seed in range(1, 13):
        add_page_picture(job, photo(seed, 400, 450))
    fake_model.answer_unscripted("cut_graphic", lambda _: {"photos": [box(0, 0, 100, 100)]})
    add_kept_photos(job)
    assert sum(item.source.came_from == "graphic_cut" for item in library_of(job)) == 12

    add_page_picture(job, photo(13, 450, 450))
    add_kept_photos(job)

    assert sum(item.source.came_from == "graphic_cut" for item in library_of(job)) == 12


@pytest.mark.parametrize("enabled,has_words", [(False, True), (True, False)])
def test_skips_unmarked_pictures_or_when_disabled(
    job: Job, settings: Settings, enabled: bool, has_words: bool
) -> None:
    settings.GRAPHIC_CUTS = enabled
    add_page_picture(job, photo(4, 400, 400), has_words=has_words)

    (original,) = add_kept_photos(job)

    assert original.source.came_from == "page_photo"
    assert handoffs("cut_graphic") == []


def test_an_empty_answer_is_shared_by_the_other_ads_of_the_page(
    job: Job, fake_model: FakeModel
) -> None:
    add_page_picture(job, photo(6, 500, 500))
    fake_model.respond("cut_graphic", {"photos": []})
    add_kept_photos(job)

    other = Job.objects.create(product=job.product, number=2)
    assert add_kept_photos(other) == []
    assert len(handoffs("cut_graphic")) == 1


def test_failed_vision_leaves_the_graphic_in_the_library(job: Job, fake_model: FakeModel) -> None:
    add_page_picture(job, photo(7, 600, 600))
    fake_model.respond("cut_graphic", OutsideServiceDown("Test failure"))

    (original,) = add_kept_photos(job)

    assert original.source.came_from == "page_photo"
    [warning] = [w for w in warnings_for_ad(job) if w["kind"] == "graphic_cut_failed"]
    assert "page picture 1 failed" in warning["text"]
    assert handoffs("label_photo") == []


def test_each_cut_uses_the_face_seen_in_its_own_rectangle(job: Job, fake_model: FakeModel) -> None:
    parent = add_page_picture(job, photo(8, 900, 500))
    parent.has_face = True
    parent.save(update_fields=["has_face"])
    fake_model.respond(
        "cut_graphic", {"photos": [box(0, 0, 50, 100), box(50, 0, 100, 100, face=True)]}
    )

    page_picture, without_face, with_face = add_kept_photos(job)

    assert has_face(job, page_picture)
    assert not has_face(job, without_face)
    assert has_face(job, with_face)


def test_a_partial_add_reuses_the_answer_and_retries_only_the_missing_cut(
    job: Job, fake_model: FakeModel
) -> None:
    add_page_picture(job, photo(9, 900, 500))
    fake_model.respond("cut_graphic", {"photos": [box(0, 0, 50, 100), box(50, 0, 100, 100)]})
    fail = True

    def label(request: ModelRequest[Any]) -> dict[str, Any]:
        if fail and request.handoff.model_dump()["photo"].endswith("450-0-900-500.png"):
            raise OutsideServiceDown("Test failure")
        return LABELLED

    fake_model.answer_unscripted("label_photo", label)
    original, first = add_kept_photos(job)
    fail = False
    (second,) = add_kept_photos(job)

    assert library_of(job) == [original, first, second]
    assert add_kept_photos(job) == []
    assert len(handoffs("cut_graphic")) == 1
    assert sum(warning["kind"] == "graphic_cuts_made" for warning in warnings_for_ad(job)) == 2


def test_labels_asked_ahead_keep_the_library_the_one_at_a_time_loop_made(
    job: Job, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The largest cut's label fails, so it neither uses up room nor drops its smaller copy
    # from another graphic. A label asked ahead of the loop is used as it is; the failed one
    # is asked again by the loop, which alone tells of it.
    add_page_picture(job, photo(20, 800, 1000))
    add_page_picture(job, photo(20, 600, 750))
    add_page_picture(job, photo(21, 700, 700))
    fake_model.answer_unscripted("cut_graphic", lambda _: {"photos": [box(0, 0, 100, 100)]})

    def label(request: ModelRequest[Any]) -> dict[str, Any]:
        if request.handoff.model_dump()["photo"].endswith("/1-0-0-800-1000.png"):
            raise OutsideServiceDown("Test failure")
        return LABELLED

    fake_model.answer_unscripted("label_photo", label)
    asked_in_the_loop: list[str] = []

    def label_in_the_loop(job: Job, key: str, *args: Any, **kwargs: Any) -> Any:
        asked_in_the_loop.append(key)
        return label_photo(job, key, *args, **kwargs)

    monkeypatch.setattr(graphic_cuts, "label_photo", label_in_the_loop)

    added = add_kept_photos(job)

    assert [(item.number, item.source.model_dump().get("of")) for item in added] == [
        (1, None),
        (2, None),
        (3, None),
        (4, 3),
        (5, 2),
    ]
    assert [
        notice["text"] for notice in warnings_for_ad(job) if notice["kind"] == "graphic_cuts_made"
    ] == [
        "Page picture 1 gave 0 kept and 1 dropped (1 labelling failed).",
        "Page picture 2 gave 1 kept as library pictures 5 and 0 dropped.",
        "Page picture 3 gave 1 kept as library pictures 4 and 0 dropped.",
    ]
    assert sum(notice["kind"] == "photo_not_labelled" for notice in warnings_for_ad(job)) == 1
    # The loop asks again only the label that failed ahead, and the copy that failure let in;
    # picture 3's cut uses its label asked ahead.
    assert asked_in_the_loop == [
        f"jobs/{job.pk}/graphic-cuts/1-0-0-800-1000.png",
        f"jobs/{job.pk}/graphic-cuts/2-0-0-600-750.png",
    ]
