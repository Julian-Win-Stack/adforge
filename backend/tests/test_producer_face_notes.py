"""The Face note on every product photo: whether it shows a stranger's face you could
recognise, driven through the chat. The picker gives it for the photos it picks; a photo it
never saw (the page's declared photos, or one the shop owner attaches) gets its own call.
The models are faked at the gateway, and the shop is served from a real local web server."""

import json
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Model
from django.db.models.signals import post_save
from django.test import Client
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents.tasks import restart_dead_producers
from chat.models import Attachment
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ModelRequest, ModelRequestFailed, UnusableReply
from jobs.library import PagePhoto, library_of
from jobs.models import Job, LibraryItem, Product, ProductPhoto
from jobs.notices import warnings_for_ad

from .conftest import (
    LABELLED,
    MUG_FRONT,
    MUG_SIDE,
    READABLE,
    FakeFirecrawl,
    handoffs,
    paid_for,
    photo,
    recorded,
    results_of,
    shampoo_picked,
)
from .test_producer_page import notices, reading, serve_the_other_photos
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

FACE = {"has_face": True}
NO_FACE = {"has_face": False}


def faces() -> list[bool]:
    """Each of the job's photos' Face note, in order."""
    return list(Job.objects.get().product.photos.values_list("has_face", flat=True))


# --- The picker's photos ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("face_images", "expected"),
    [
        # I8 is the shampoo, I10 the splash and I15 the lather.
        pytest.param([10], [False, True, False], id="a picked photo marked with a face"),
        # I16 is a thumbnail of I8's photo: the copy is merged into it, and marks it.
        pytest.param([16], [True, False, False], id="a merged copy marked with a face"),
        # I23 is the conditioner, which wasn't picked, and there is no I99.
        pytest.param([23, 99], [False, False, False], id="marks of photos not kept"),
    ],
)
def test_the_picker_marks_which_picked_photos_have_a_face(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    face_images: list[int],
    expected: list[bool],
) -> None:
    serve_the_other_photos(httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "pick_photos",
        shampoo_picked(
            {"gallery_images": [8, 10, 16], "more_images": [15], "face_images": face_images}
        ),
    )

    say(f"Make an ad for {shampoo_page_url}")

    assert results_of("read_page")[0].endswith("Kept 3 product photos.")
    assert faces() == expected
    # The picker gave every note in the call that picked the photos.
    assert "note_face" not in paid_for()
    assert notices(api, session_id) == []


# --- Photos the picker never saw ------------------------------------------------------------


@pytest.mark.parametrize("front_label_fails", [False, True], ids=["all-labels", "one-label-fails"])
def test_page_face_notes_and_labels_overlap_without_reordering_the_photos(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    front_label_fails: bool,
) -> None:
    faces_ready = threading.Barrier(2, timeout=15)
    labels_ready = threading.Barrier(2, timeout=15)
    reading(fake_model, product_page_url)
    fake_model.respond("check_page", READABLE)

    def note_face(request: ModelRequest[Any]) -> dict[str, bool]:
        faces_ready.wait()
        return {"has_face": request.handoff.model_dump()["photo"].endswith("/mug-front.png")}

    def label_photo(request: ModelRequest[Any]) -> dict[str, Any]:
        labels_ready.wait()
        photo_name = request.handoff.model_dump()["photo"].rsplit("/", 1)[1]
        if front_label_fails and photo_name == "mug-front.png":
            raise UnusableReply("The model refused", input_tokens=1_000, output_tokens=10)
        return {**LABELLED, "label": f"Mug seen in {photo_name}"}

    fake_model.answer_unscripted("note_face", note_face)
    fake_model.answer_unscripted("label_photo", label_photo)
    say(f"Make an ad for {product_page_url}")

    job = Job.objects.get()
    assert [
        (photo.position, photo.has_face, file_store.read(photo.file))
        for photo in job.product.photos.all()
    ] == [
        (1, True, MUG_FRONT),
        (2, False, MUG_SIDE),
    ]
    ordered_library = [(item.number, item.source, item.label) for item in library_of(job)]
    if front_label_fails:
        assert ordered_library == [(1, PagePhoto(photo=2), "Mug seen in mug-side.png")]
        assert any("mug-front.png shows failed" in text for _, text in recorded(api, session_id))
    else:
        assert ordered_library == [
            (1, PagePhoto(photo=1), "Mug seen in mug-front.png"),
            (2, PagePhoto(photo=2), "Mug seen in mug-side.png"),
        ]


def test_a_page_asks_about_up_to_12_photos_at_once_for_face_notes_and_for_labels(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    urls = [f"/cap-photo-{index}.png" for index in range(14)]
    for index, path in enumerate(urls):
        httpserver.expect_request(path).respond_with_data(photo(index), content_type="image/png")
    declared = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Stoneware mug",
            "image": urls,
        }
    )
    httpserver.expect_request("/products/mug").respond_with_data(
        f'<h1>Stoneware mug</h1><script type="application/ld+json">{declared}</script>',
        content_type="text/html",
    )
    link = httpserver.url_for("/products/mug")
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)
    peaks = {"note_face": 0, "label_photo": 0}

    def observe(
        purpose: str, result: dict[str, Any]
    ) -> Callable[[ModelRequest[Any]], dict[str, Any]]:
        lock = threading.Lock()
        first_twelve = threading.Barrier(12, timeout=15)
        started = active = 0

        def answer(_: ModelRequest[Any]) -> dict[str, Any]:
            nonlocal started, active
            with lock:
                started += 1
                first_batch = started <= 12
                active += 1
                peaks[purpose] = max(peaks[purpose], active)
            if first_batch:
                first_twelve.wait()
                time.sleep(0.1)
            with lock:
                active -= 1
            return result

        return answer

    fake_model.answer_unscripted("note_face", observe("note_face", NO_FACE))
    fake_model.answer_unscripted("label_photo", observe("label_photo", LABELLED))
    say(f"Make an ad for {link}")

    assert peaks == {"note_face": 12, "label_photo": 12}
    assert paid_for().count("note_face") == paid_for().count("label_photo") == len(urls)
    assert [item.number for item in library_of(Job.objects.get())] == list(range(1, 15))


def test_a_kept_declared_photo_gets_its_own_face_note_when_picking_fails(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", *[OutsideServiceDown("503 from the provider")] * 3)
    fake_model.answer_unscripted(
        "note_face",
        lambda request: {"has_face": request.handoff.model_dump()["photo"].endswith("&width=1920")},
    )

    say(f"Make an ad for {shampoo_page_url}")

    assert faces() == [True]
    # Both declared links show the same photo. The face note reads the one kept file.
    photos = list(Job.objects.get().product.photos.all())
    calls = {
        call.handoff["photo"]: [image["key"] for image in call.images]
        for call in ModelCall.objects.filter(purpose="note_face")
    }
    assert calls == {photo.source_url: [photo.file] for photo in photos}
    assert paid_for().count("note_face") == 1


def test_a_photo_the_shop_owner_attaches_gets_its_own_face_note(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    link = a_page_with_no_photos(httpserver)
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)
    say(f"Make an ad for {link}")
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "use_photos",
                    {
                        "photos": [
                            {"photo": 1, "shows": "the product"},
                            {"photo": 2, "shows": "the product"},
                        ]
                    },
                )
            ]
        ),
        turn(says="Got them."),
    )
    fake_model.respond("note_face", NO_FACE, FACE)

    say("Here are two photos of it", ("front.png", MUG_FRONT), ("side.png", MUG_SIDE))

    assert results_of("use_photos") == [
        "Added 2 of the shop owner's photos. The job now has 2 product photos."
    ]
    assert faces() == [False, True]
    attached = list(Attachment.objects.order_by("position").values_list("file", flat=True))
    assert [given["photo"] for given in handoffs("note_face")] == attached
    assert [file_store.read(key) for key in attached] == [MUG_FRONT, MUG_SIDE]


@pytest.mark.parametrize(
    "fails",
    [
        pytest.param(
            UnusableReply("The model refused", input_tokens=1_000, output_tokens=10),
            id="an answer that can't be used",
        ),
        pytest.param(OutsideServiceDown("503 from the provider"), id="the provider stays down"),
        pytest.param(ModelRequestFailed("Invalid image dimensions"), id="the request was refused"),
        # Told why and asked again inside read_page, the note breaks its rule again.
        pytest.param({"has_face": "maybe"}, id="an answer that breaks its rule twice"),
    ],
)
def test_a_failed_face_note_is_the_safe_side_and_doesnt_stop_the_job(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
    fails: BaseException | dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The mug's page is read plainly, so its declared photos are used.
    reading(fake_model, product_page_url)
    fake_model.respond("check_page", READABLE)

    def face_note(request: ModelRequest[Any]) -> dict[str, Any]:
        if not request.handoff.model_dump()["photo"].endswith("/mug-front.png"):
            return NO_FACE
        if isinstance(fails, dict):
            return fails
        raise fails

    fake_model.answer_unscripted("note_face", face_note)

    say(f"Make an ad for {product_page_url}")

    assert results_of("read_page")[0].endswith("Kept 2 product photos.")
    # A photo that couldn't be noted counts as having a face, recorded in red for the developer
    # with its warning line, never shown in the chat (spec #272).
    assert faces() == [True, False]
    assert Job.objects.get().status == Job.Status.PAGE_READ
    assert not [text for _, text in notices(api, session_id) if "face" in text.lower()]
    said = [text for level, text in recorded(api, session_id) if "face" in text.lower()]
    assert said == [
        "Checking whether one of the product's photos shows a stranger's face didn't work "
        "this time, so it counts as showing one: it is used only when no other photo shows "
        "what the ad needs."
    ]
    assert [level for level, text in recorded(api, session_id) if text == said[0]] == ["problem"]
    assert said[0] in [warning["text"] for warning in warnings_for_ad(Job.objects.get())]
    # The server log says why.
    why = "has_face" if isinstance(fails, dict) else str(fails)
    assert any(why in record.message for record in caplog.records if record.levelname == "WARNING")


def test_an_attached_photo_whose_face_note_fails_counts_as_having_a_face(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    link = a_page_with_no_photos(httpserver)
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)
    say(f"Make an ad for {link}")
    fake_model.respond(
        "produce",
        turn(calls=[("use_photos", {"photos": [{"photo": 1, "shows": "the product"}]})]),
        turn(says="Got it."),
    )
    fake_model.respond(
        "note_face", UnusableReply("The model refused", input_tokens=1_000, output_tokens=10)
    )

    say("Here's a photo of it", ("front.png", MUG_FRONT))

    assert results_of("use_photos") == [
        "Added 1 of the shop owner's photos. The job now has 1 product photo."
    ]
    assert faces() == [True]


# --- Paid once ------------------------------------------------------------------------------


@pytest.mark.parametrize("saved_model", [ProductPhoto, LibraryItem], ids=["face-notes", "labels"])
def test_a_page_read_again_after_a_restart_pays_for_no_photo_note_twice(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
    saved_model: type[Model],
) -> None:
    fake_model.respond(
        "produce", turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})])
    )
    fake_model.respond("check_page", READABLE)
    fake_model.answer_unscripted(
        "note_face",
        lambda request: {
            "has_face": request.handoff.model_dump()["photo"].endswith("/mug-front.png")
        },
    )

    # Both answers for this stage have arrived when the worker stops saving the second.
    def second_saved(row: ProductPhoto | LibraryItem) -> bool:
        return (row.position if isinstance(row, ProductPhoto) else row.number) == 2

    with the_worker_stops(post_save, saved_model, when=second_saved), pytest.raises(WorkerStopped):
        say(f"Make an ad for {product_page_url}")
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I read your mug's page."))
    # What would be noted, were the photos wrongly paid for again.
    fake_model.respond("note_face", NO_FACE, FACE)

    restart_dead_producers()

    # The photos are kept again under new keys, and their notes are the ones paid for.
    photos = Job.objects.get().product.photos.all()
    assert [(file_store.read(photo.file), photo.has_face) for photo in photos] == [
        (MUG_FRONT, True),
        (MUG_SIDE, False),
    ]
    assert paid_for().count("note_face") == 2
    assert paid_for().count("label_photo") == 2
    assert [item.source for item in library_of(Job.objects.get())] == [
        PagePhoto(photo=1),
        PagePhoto(photo=2),
    ]


def test_a_billed_face_failure_keeps_its_safe_result_after_an_earlier_photo_is_interrupted(
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    later_photo_failed = threading.Event()
    fake_model.respond(
        "produce", turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})])
    )
    fake_model.respond("check_page", READABLE)

    def wait_for_later_photo(request: ModelRequest[Any]) -> dict[str, Any]:
        if request.handoff.model_dump()["photo"].endswith("/mug-front.png"):
            assert later_photo_failed.wait(timeout=15)
            raise WorkerStopped
        raise UnusableReply("The model refused", input_tokens=1_000, output_tokens=10)

    def found_face_failure(instance: Job, **_: Any) -> None:
        if any(warning["kind"] == "face_not_noted" for warning in instance.ad_warnings):
            later_photo_failed.set()

    fake_model.answer_unscripted("note_face", wait_for_later_photo)
    post_save.connect(found_face_failure, sender=Job)
    try:
        with pytest.raises(WorkerStopped):
            say(f"Make an ad for {product_page_url}")
    finally:
        post_save.disconnect(found_face_failure, sender=Job)
    assert not Job.objects.get().product.photos.exists()

    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I read your mug's page."))
    fake_model.answer_unscripted("note_face", lambda _: NO_FACE)
    restart_dead_producers()

    assert faces() == [False, True]
    job = Job.objects.get()
    assert job is not None
    failed_photo = job.product.photos.get(position=2)
    (record,) = ModelCall.objects.filter(
        purpose="note_face", handoff={"photo": failed_photo.source_url}
    )
    assert record.outcome == ModelCall.Outcome.FAILED
    assert record.cost_usd is not None and record.cost_usd > 0
    assert sum(warning["kind"] == "face_not_noted" for warning in warnings_for_ad(job)) == 1


# --- Shown in the admin -----------------------------------------------------------------------


def test_the_face_note_is_shown_in_the_admin(admin_client: Client) -> None:
    job = Job.objects.create(product=Product.objects.create(product_url="https://shop.example/mug"))
    ProductPhoto.objects.create(product=job.product, position=1, file="photo-1.png", has_face=True)

    page = admin_client.get(f"/admin/jobs/product/{job.product_id}/change/")

    assert page.status_code == 200
    assert "Has face" in page.content.decode()


def a_page_with_no_photos(httpserver: HTTPServer) -> str:
    """A product page with no photos on it. Gives the link."""
    httpserver.expect_request("/products/mug").respond_with_data(
        "<html><body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    return httpserver.url_for("/products/mug")


def test_a_photo_kept_before_face_notes_counts_as_having_a_face() -> None:
    # Never noted, so it's taken as one with a face, as a photo whose noting failed is.
    executor = MigrationExecutor(connection)
    before = [("jobs", "0027_firecrawl_answers_kept")]
    executor.migrate(before)
    old = executor.loader.project_state(before).apps
    job = old.get_model("jobs", "Job").objects.create(product_url="https://shop.example/mug")
    old.get_model("jobs", "ProductPhoto").objects.create(job=job, position=1, file="photo-1")

    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())

    assert ProductPhoto.objects.get().has_face is True
