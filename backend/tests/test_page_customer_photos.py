"""The page's customer photos are read once in background work owned by the ad."""

import io
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection, transaction
from django.utils import timezone
from PIL import Image
from pytest_django import Settings

from adforge import file_store
from agents import page_customer_photos, page_video_watch, tasks
from chat.models import Session
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import ModelRequest
from jobs import library_items, notices, page, product_edges
from jobs.library import CustomerPhoto, library_of
from jobs.models import Job, PageCustomerPhotoRun, Product

from .conftest import WrittenAtOnce
from .library_photos import label, page_photo

pytestmark = pytest.mark.django_db(transaction=True)

REVIEW = "https://cdn.airreviews.io/cdn/image/submitReview/one.webp?width=200"
REVIEW_FULL = "https://cdn.airreviews.io/cdn/image/submitReview/one.webp"
SHOP = "https://shop.example/products/mug"
SHOP_REVIEW = "https://shop.example/review.png"
THIRD = "https://shop.example/third-review.png"
STATUS = PageCustomerPhotoRun.Status


def _image(colour: str) -> bytes:
    image = io.BytesIO()
    Image.new("RGB", (500, 400), colour).save(image, "PNG")
    return image.getvalue()


@pytest.fixture
def read_job() -> Job:
    return Job.objects.create(
        product=Product.objects.create(product_url=SHOP, page_html_key="accepted.html")
    )


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    monkeypatch.setattr(
        tasks.run_page_customer_photos, "apply_async", lambda *, args, retry: calls.extend(args)
    )
    return calls


@pytest.fixture(autouse=True)
def _queue_in_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_customer_photos, "_publishing", WrittenAtOnce())


def test_the_background_run_downloads_three_photos_and_keeps_two(
    read_job: Job,
    queued: list[int],
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = read_job
    for side in ("front", "side", "back", "top"):
        page_photo(job, label("side", side, "green", f"The mug from the {side}."))
    shop_files = list(job.product.photos.order_by("position").values_list("file", flat=True))
    files = {
        REVIEW_FULL: _image("orange"),
        SHOP_REVIEW: _image("green"),
        THIRD: _image("yellow"),
    }
    downloaded: list[str] = []

    def download(url: str, *, max_bytes: int, what: str) -> page.Download:
        assert not connection.in_atomic_block
        assert max_bytes == page.MAX_PHOTO_BYTES
        assert PageCustomerPhotoRun.objects.get().status == STATUS.RUNNING
        downloaded.append(url)
        return page.Download(url, files[url], "image/png", None)

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        assert not connection.in_atomic_block
        assert "Mug" in request.instructions
        assert [image.key for image in request.images[1:]] == shop_files[:3]
        image = file_store.read(request.images[0].key)
        return {
            "same_product": "no" if image == files[THIRD] else "yes",
            "box": [0, 0, 100, 100],
            "sharp": "yes",
            "side": "back" if image == files[SHOP_REVIEW] else "front",
            "how": "held",
            "colour": "green",
        }

    monkeypatch.setattr(page, "download", download)
    fake_model.answer_unscripted("screen_customer_photo", look)
    with transaction.atomic():
        page_customer_photos.prepare(job, [REVIEW, SHOP_REVIEW, THIRD], product_name="Mug")
        assert not queued
    (run_id,) = queued
    assert PageCustomerPhotoRun.objects.get().status == STATUS.QUEUED
    tasks.run_page_customer_photos(run_id)
    assert PageCustomerPhotoRun.objects.get().status == STATUS.DONE
    assert downloaded == [REVIEW_FULL, SHOP_REVIEW, THIRD]
    assert list(
        job.product.photos.filter(from_customer=True)
        .order_by("position")
        .values_list("source_url", flat=True)
    ) == [REVIEW, SHOP_REVIEW]
    customer_photos = [
        item
        for item in library_of(job, include_customer_photos=True)
        if isinstance(item.source, CustomerPhoto)
    ]
    assert len(customer_photos) == 2
    assert all(product_edges.saved_mark(job, item) for item in customer_photos)
    assert (
        ModelCall.objects.filter(job=job, purpose="screen_customer_photo", tool_call=None).count()
        == 3
    )

    page_customer_photos.prepare(job, [REVIEW, SHOP_REVIEW, THIRD], product_name="Mug")
    page_customer_photos.resume(job)
    tasks.run_page_customer_photos(run_id)
    assert queued == [run_id]
    assert len(downloaded) == 3
    job.refresh_from_db()
    assert [
        warning["text"]
        for warning in notices.warnings_for_ad(job)
        if warning["kind"] == "customer_photos_read"
    ] == ["Customer photos on the page: 3. Looked at: 3. Passed: 2. Kept: 2."]


@pytest.mark.parametrize("with_photos", [True, False])
def test_disabled_work_or_a_page_without_customer_photos_does_not_queue(
    read_job: Job, queued: list[int], settings: Settings, with_photos: bool
) -> None:
    settings.CUSTOMER_PHOTOS = not with_photos
    page_customer_photos.prepare(read_job, [REVIEW] if with_photos else [], product_name="Mug")
    assert not PageCustomerPhotoRun.objects.exists()
    assert not queued
    assert not read_job.product.photos.exists()


def test_a_restart_resumes_a_running_read_without_paying_for_the_same_look_twice(
    read_job: Job,
    queued: list[int],
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class WorkerStopped(BaseException):
        pass

    def stop_before_adding(*_: object) -> None:
        raise WorkerStopped

    page_photo(read_job, label("side", "front", "green", "The mug."))
    data = _image("orange")
    monkeypatch.setattr(
        page, "download", lambda url, **_: page.Download(url, data, "image/png", None)
    )
    fake_model.respond(
        "screen_customer_photo",
        {
            "same_product": "yes",
            "box": [0, 0, 100, 100],
            "sharp": "yes",
            "side": "front",
            "how": "held",
            "colour": "green",
        },
    )
    page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
    (run_id,) = queued
    with monkeypatch.context() as patch:
        patch.setattr(library_items, "add_customer_photo", stop_before_adding)
        with pytest.raises(WorkerStopped):
            tasks.run_page_customer_photos(run_id)

    assert PageCustomerPhotoRun.objects.get().status == STATUS.RUNNING
    page_customer_photos.recover(worker_started=True)
    assert PageCustomerPhotoRun.objects.get().status == STATUS.QUEUED
    assert queued == [run_id, run_id]
    for delivery in queued:
        tasks.run_page_customer_photos(delivery)

    assert PageCustomerPhotoRun.objects.get().status == STATUS.DONE
    assert read_job.product.photos.filter(from_customer=True).count() == 1
    assert ModelCall.objects.filter(purpose="screen_customer_photo", job=read_job).count() == 1


def test_a_restart_resends_a_queued_read_and_replacing_the_page_retires_it(
    read_job: Job, queued: list[int]
) -> None:
    page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
    (original,) = queued
    page_customer_photos.recover(worker_started=True)
    assert queued == [original, original]

    with page_video_watch.resetting_page(read_job, replace_gallery=True):
        read_job.product.page_html_key = "replacement.html"
        read_job.product.save(update_fields=["page_html_key"])
        page_customer_photos.prepare(read_job, [SHOP_REVIEW], product_name="Another mug")

    assert queued == [original, original, PageCustomerPhotoRun.objects.get().pk]
    tasks.run_page_customer_photos(original)
    replacement = PageCustomerPhotoRun.objects.get()
    assert replacement.pk != original
    assert replacement.urls == [SHOP_REVIEW]
    assert replacement.status == STATUS.QUEUED


def test_a_same_link_without_shop_photos_keeps_the_completed_run(
    read_job: Job, queued: list[int]
) -> None:
    page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
    (original,) = queued
    tasks.run_page_customer_photos(original)
    assert PageCustomerPhotoRun.objects.get().status == STATUS.DONE

    for page_key, has_photo in [("reread.html", False), ("has-photo.html", True)]:
        with page_video_watch.resetting_page(read_job, replace_gallery=False):
            read_job.product.page_html_key = ""
            read_job.product.save(update_fields=["page_html_key"])
        if has_photo:
            page_photo(read_job, label("side", "front", "green", "The mug."))
        read_job.product.page_html_key = page_key
        read_job.product.save(update_fields=["page_html_key"])
        page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
        assert (PageCustomerPhotoRun.objects.get().pk != original) == has_photo
    assert queued == [original, PageCustomerPhotoRun.objects.get().pk]


def test_a_paused_or_busy_chat_leaves_its_customer_photos_queued(
    read_job: Job, queued: list[int], settings: Settings
) -> None:
    settings.ONE_AD_AT_A_TIME = True
    session = Session.objects.create(paused_at=timezone.now())
    read_job.product.session = session
    read_job.product.save(update_fields=["session"])
    page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
    (run_id,) = queued
    tasks.run_page_customer_photos(run_id)
    assert PageCustomerPhotoRun.objects.get().status == STATUS.QUEUED
    Session.objects.filter(pk=session.pk).update(paused_at=None)
    page_customer_photos.resume_for_session(session)
    assert queued == [run_id, run_id]

    busy = Session.objects.create(producer_running=True)
    tasks.run_page_customer_photos(run_id)
    assert PageCustomerPhotoRun.objects.get().status == STATUS.QUEUED
    busy.delete()
    tasks.run_page_customer_photos(run_id)
    assert PageCustomerPhotoRun.objects.get().status == STATUS.DONE


def test_a_dead_childs_running_read_stops_counting_as_work(
    read_job: Job, queued: list[int], settings: Settings
) -> None:
    session = Session.objects.create()
    read_job.product.session = session
    read_job.product.save(update_fields=["session"])
    page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
    running = PageCustomerPhotoRun.objects.filter(pk=queued[0])
    now = timezone.now()
    running.update(status=STATUS.RUNNING, taken_at=now, seen_at=now)
    assert tasks.working_chats(Session.objects.filter(pk=session.pk)).exists()
    page_customer_photos.recover()
    assert running.get().status == STATUS.RUNNING
    stale = now - timedelta(seconds=settings.STEP_FAILED_AFTER_SECONDS + 1)
    running.update(seen_at=stale)
    page_customer_photos.recover()
    assert running.get().status == STATUS.FAILED
    assert not tasks.working_chats(Session.objects.filter(pk=session.pk)).exists()
    read_job.refresh_from_db()
    assert any(
        warning["kind"] == notices.CUSTOMER_PHOTOS_FAILED.name
        for warning in notices.warnings_for_ad(read_job)
    )


def test_a_run_failure_is_recorded_and_planning_continues(
    read_job: Job,
    queued: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broke(*_: object, **__: object) -> page.Download:
        raise RuntimeError("download could not start")

    page_photo(read_job, label("side", "front", "green", "The mug."))
    monkeypatch.setattr(page, "download", broke)
    page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
    (run_id,) = queued
    tasks.run_page_customer_photos(run_id)
    assert PageCustomerPhotoRun.objects.get().status == STATUS.FAILED
    read_job.refresh_from_db()
    assert any(
        warning["kind"] == notices.CUSTOMER_PHOTOS_FAILED.name
        for warning in notices.warnings_for_ad(read_job)
    )
    sleeps: list[float] = []
    monkeypatch.setattr(page_customer_photos, "sleep", sleeps.append)
    page_customer_photos.wait_for_run(read_job)
    assert not sleeps


def test_the_run_caps_downloads_and_records_unreadable_files(
    read_job: Job, queued: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    links = ["blob:an-inline-photo", *(f"https://shop.example/review-{n}.png" for n in range(30))]

    def unreadable(url: str, **_: object) -> page.Download:
        checked.append(url)
        raise page.PageUnreadable("file over the photo size limit")

    checked: list[str] = []
    page_photo(read_job, label("side", "front", "green", "The mug."))
    monkeypatch.setattr(page, "download", unreadable)
    page_customer_photos.prepare(read_job, links, product_name="Mug")
    (run_id,) = queued
    tasks.run_page_customer_photos(run_id)
    assert checked == links[1:30]
    assert PageCustomerPhotoRun.objects.get().status == STATUS.DONE
    read_job.refresh_from_db()
    kinds = [row["kind"] for row in notices.warnings_for_ad(read_job)]
    assert kinds.count(notices.CUSTOMER_PHOTOS_OVER_LIMIT.name) == 1
    assert kinds.count(notices.CUSTOMER_PHOTO_UNREADABLE.name) == 30


def test_a_queue_failure_keeps_the_run_queued_with_a_notice(
    read_job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(**_: object) -> None:
        raise OSError("broker unavailable")

    monkeypatch.setattr(tasks.run_page_customer_photos, "apply_async", unavailable)
    page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
    assert PageCustomerPhotoRun.objects.get().status == STATUS.QUEUED
    read_job.refresh_from_db()
    assert any(
        warning["kind"] == notices.CUSTOMER_PHOTOS_NOT_QUEUED.name
        for warning in notices.warnings_for_ad(read_job)
    )


def test_planning_waits_for_pending_customer_photos_up_to_the_limit(
    read_job: Job, queued: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    def finish(seconds: float) -> None:
        slept.append(seconds)
        PageCustomerPhotoRun.objects.filter(pk=run_id).update(status=STATUS.DONE)

    slept: list[float] = []
    monkeypatch.setattr(page_customer_photos, "sleep", finish)
    page_customer_photos.wait_for_run(read_job)
    assert not slept
    page_customer_photos.prepare(read_job, [REVIEW], product_name="Mug")
    (run_id,) = queued
    running = PageCustomerPhotoRun.objects.filter(pk=run_id)
    running.update(status=STATUS.RUNNING, taken_at=timezone.now())
    page_customer_photos.wait_for_run(read_job)
    assert len(slept) == 1

    running.update(status=STATUS.RUNNING)
    monkeypatch.setattr(page_customer_photos, "PLAN_WAIT_SECONDS", 0)
    page_customer_photos.wait_for_run(read_job)
    assert len(slept) == 1
    read_job.refresh_from_db()
    assert any(
        warning["kind"] == notices.CUSTOMER_PHOTOS_WAIT_EXPIRED.name
        for warning in notices.warnings_for_ad(read_job)
    )
