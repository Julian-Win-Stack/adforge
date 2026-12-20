"""A customer's photo is stored separately from the shop pictures the app uses."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.page_video_watch import resetting_page
from agents.scene_agent import real_product_again
from chat import ideas_wait, owner_waiting
from chat.models import Session
from gateway.fake import FakeModel
from gateway.types import BlockedBySafetyFilter
from jobs import (
    ad_words,
    as_the_product,
    end_card_example,
    library_items,
    notices,
    on_screen_check,
    plan_edits,
    product_options,
    real_pictures,
    work,
)
from jobs.library import library_of
from jobs.library_sheets import sheets_for_producer
from jobs.models import Job, ProducedItem, Product, ProductPhoto, Scene

from .conftest import LABELLED, photo, recorded
from .library_photos import label, page_photo

pytestmark = pytest.mark.django_db


def test_a_customer_photo_has_its_own_source_and_is_labelled_from_its_file(
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = Job.objects.create(product=Product.objects.create(product_url="https://shop.example/p"))
    key = file_store.save("customer.png", photo(201))
    link = "https://shop.example/review-photo.png"
    fake_model.respond("label_photo", {**LABELLED, "side": "back", "person": "body"})
    fake_model.respond("note_face", {"has_face": True})

    def unexpected_check(job: Job) -> None:
        pytest.fail("A customer photo must be marked as failing without an on-screen check")

    monkeypatch.setattr(on_screen_check, "check_soon", unexpected_check)

    item = library_items.add_customer_photo(job, key, link)

    assert item is not None
    saved = job.product.photos.get(from_customer=True)
    assert saved.file == key
    assert saved.source_url == link
    assert item.source.model_dump() == {"came_from": "customer_photo", "photo": saved.position}
    assert library_items.from_customer(item)
    assert library_items.came_from(item.source) == "a customer's photo on the shop's page"
    assert not library_items.is_original_shop_photo(item)
    assert item.side == "back"
    assert item.person == "body"
    assert item.pixel_note == saved.pixel_note and saved.pixel_note
    assert as_the_product.has_face(job, item)
    assert item.on_screen == on_screen_check.FAILS
    assert item.on_screen_note == "a customer's photo"
    assert library_items.add_customer_photo(job, key, link) == item
    assert library_of(job, include_customer_photos=True) == [item]
    assert library_items.add_kept_photos(job) == []
    assert library_items.originals(job) == []
    assert library_items.library_text(job) == ""
    scene = Scene(job=job, number=1)
    assert plan_edits.packaging_missing(scene, number=item.number) is not None
    proposed = ProducedItem(job=job, sent={"form": {"how": "cropped", "real_photo": item.number}})
    assert not real_product_again.holds_own_photo(proposed)


def test_customer_photos_are_invisible_to_existing_picture_readers(fake_model: FakeModel) -> None:
    session = Session.objects.create()
    product = Product.objects.create(
        session=session,
        product_url="https://shop.example/p",
        page_html_key="page.html",
        page_text="A mug.",
        product_options=["Tall", "Short"],
    )
    job = Job.objects.create(session=session, product=product, product_option="Short")
    ToolCall.objects.create(
        job=job, session=session, agent="producer", tool="read_page", call_id="read", arguments={}
    )
    number = page_photo(job, label("side", "front", "green", "A green mug."))
    product.library.filter(number=number).update(person="none", on_screen=on_screen_check.PASSES)
    job.product_photos = [number]

    def reads() -> tuple[object, ...]:
        return (
            library_items.library_text(job),
            sheets_for_producer(job, from_library_number=1, most_sheets=4),
            as_the_product.chosen(job, job.product_photos),
            work.end_card_photo(job, say=False),
            end_card_example.working_card(job),
            ad_words.product_photo_colours(job),
            ad_words.assets_for(job),
            ideas_wait.for_session(session),
            product_options.in_the_photos(product),
        )

    before = reads()
    shop_list, shop_shows_person = real_pictures.plan_list(job)
    screen_before, logo_before = ad_words.screen_states(product)
    fake_model.respond(
        "label_photo", {**LABELLED, "option": "Tall"}, {**LABELLED, "option": "Short"}
    )
    first = library_items.add_customer_photo(
        job, file_store.save("first.png", photo(201)), "https://shop.example/first.png"
    )
    second = library_items.add_customer_photo(
        job, file_store.save("second.png", photo(202)), "https://shop.example/second.png"
    )

    assert first is not None and second is not None
    assert (first.number, second.number) == (number + 1, number + 2)
    assert first.option == "Tall"
    assert product_options.usable(job, [first, second]) == [second]
    assert reads() == before
    picture_list, shows_person = real_pictures.plan_list(job)
    shop, heading, customer = picture_list.partition(real_pictures.CUSTOMER_HEADING)
    assert shop.rstrip() == shop_list
    assert shows_person == shop_shows_person
    assert heading and any(line.startswith(f"{second.number}. ") for line in customer.splitlines())
    assert not any(line.startswith(f"{first.number}. ") for line in customer.splitlines())
    screen, logo = ad_words.screen_states(product)
    assert screen[: len(screen_before)] == screen_before
    assert logo == logo_before
    assert [item.state for item in screen[len(screen_before) :]] == [ad_words.FAILED] * 2
    assert library_items.add_kept_photos(job) == []
    assert not owner_waiting.asks_the_owner(session, session.created_at)
    product.photos.filter(from_customer=False).delete()
    assert owner_waiting.asks_the_owner(session, session.created_at)


def test_replacing_the_page_removes_customer_photos_and_keeps_owner_uploads(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.create(product=Product.objects.create(product_url="https://shop.example/p"))
    upload = file_store.save("owner.png", photo(201))
    work.keep_attached_photo(job, upload, has_face=False)
    (owner,) = library_items.add_kept_photos(job)
    buyer = library_items.add_customer_photo(
        job, file_store.save("buyer.png", photo(202)), "https://shop.example/buyer.png"
    )
    assert buyer is not None

    with resetting_page(job, replace_gallery=True):
        assert library_of(job, include_customer_photos=True) == [owner]
        assert list(job.product.photos.values_list("file", flat=True)) == [upload]


def test_a_photo_that_cannot_be_labelled_is_left_out_and_can_be_retried(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
) -> None:
    product = Product.objects.create(session_id=session_id, product_url="https://shop.example/p")
    job = Job.objects.create(product=product, session_id=session_id)
    file = file_store.save("buyer.png", photo(202))
    link = "https://shop.example/buyer.png"
    fake_model.respond("label_photo", BlockedBySafetyFilter("blocked"), LABELLED)

    assert library_items.add_customer_photo(job, file, link) is None
    assert not job.product.photos.exists()
    assert library_of(job, include_customer_photos=True) == []
    ((level, warning),) = recorded(api, session_id, kind=notices.PHOTO_NOT_LABELLED.name)
    assert level == "problem"
    assert link in warning

    added = library_items.add_customer_photo(job, file, link)

    assert added is not None
    assert added.number == 1


def test_a_replaced_page_gets_fresh_labels_and_face_notes_for_a_changed_photo(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.create(product=Product.objects.create(product_url="https://shop.example/p"))
    link = "https://shop.example/buyer.png"
    fake_model.respond("label_photo", LABELLED, {**LABELLED, "side": "back"})
    fake_model.respond("note_face", {"has_face": False}, {"has_face": True})
    first = library_items.add_customer_photo(job, file_store.save("first.png", photo(201)), link)
    assert first is not None
    assert first.side == "front"
    assert not as_the_product.has_face(job, first)

    with resetting_page(job, replace_gallery=True):
        job.product.page_html_key = "new-page.html"
        job.product.save(update_fields=["page_html_key"])
    second = library_items.add_customer_photo(job, file_store.save("second.png", photo(202)), link)

    assert second is not None
    assert second.side == "back"
    assert as_the_product.has_face(job, second)


def test_a_customer_photo_prepared_after_page_replacement_is_recorded_and_not_kept(
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    session_id: str,
) -> None:
    product = Product.objects.create(session_id=session_id, product_url="https://shop.example/p")
    job = Job.objects.create(product=product, session_id=session_id)
    link = "https://shop.example/buyer.png"
    key = file_store.save("buyer.png", photo(201))

    def note_face_after_replacement(job: Job, source: str, file: str) -> bool:
        Product.objects.filter(pk=job.product_id).update(page_html_key="new-page.html")
        return False

    monkeypatch.setattr(work, "note_face", note_face_after_replacement)
    assert library_items.add_customer_photo(job, key, link) is None

    assert not job.product.photos.exists()
    assert library_of(job, include_customer_photos=True) == []
    ((_, warning),) = recorded(api, session_id, kind=notices.CUSTOMER_PHOTO_PAGE_REPLACED.name)
    assert link in warning


def test_a_customer_photo_at_a_shop_photos_key_cannot_override_its_verdict(
    fake_model: FakeModel,
) -> None:
    job = Job.objects.create(product=Product.objects.create(product_url="https://shop.example/p"))
    key = file_store.save("shop.png", photo(201))
    work.keep_attached_photo(job, key, has_face=False)
    (shop,) = library_items.add_kept_photos(job)
    job.product.library.filter(number=shop.number).update(on_screen=on_screen_check.PASSES)
    fake_model.respond("note_face", {"has_face": True})
    added = library_items.add_customer_photo(job, key, "https://shop.example/buyer.png")

    assert added is not None and added.on_screen == on_screen_check.FAILS
    assert on_screen_check.passing_files(job, [key]) == {key}
    assert not as_the_product.has_face(job, shop)


@pytest.mark.django_db(transaction=True)
def test_old_product_photos_and_library_items_load_after_the_new_source_migration() -> None:
    before = [("jobs", "0170_merge_scene_and_shop_photo")]
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(before)
        old = executor.loader.project_state(before).apps
        product = old.get_model("jobs", "Product").objects.create(
            product_url="https://shop.example/p"
        )
        job = old.get_model("jobs", "Job").objects.create(product_id=product.pk)
        saved = old.get_model("jobs", "ProductPhoto").objects.create(
            product_id=product.pk,
            position=1,
            file="shop.png",
            source_url="https://shop.example/shop.png",
        )
        old.get_model("jobs", "LibraryItem").objects.create(
            product_id=product.pk,
            number=1,
            file="shop.png",
            source={"came_from": "page_photo", "photo": 1},
            **LABELLED,
        )

        MigrationExecutor(connection).migrate(latest)

        assert not ProductPhoto.objects.get(pk=saved.pk).from_customer
        (photo_item,) = library_of(Job.objects.get(pk=job.pk), include_customer_photos=True)
        assert photo_item.source.model_dump() == {"came_from": "page_photo", "photo": 1}
        assert photo_item.label == LABELLED["label"]
    finally:
        MigrationExecutor(connection).migrate(latest)
