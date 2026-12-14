"""A page read downloads its picked photos side by side and asks about up to 12 of them at a
time, yet keeps exactly what it kept one by one: the same photos, in page order, the same
copies and the same skipped-photo notice, whichever download finishes first."""

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from gateway.fake import FakeModel
from jobs import page, threads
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
from .test_photo_matching import png, product_photo
from .test_producer_page import reading
from .test_producer_page_media import hidden_picture, mark, marks_of

# Long enough for any download on a slow machine; a read that downloads one photo at a time
# waits this long once and then fails.
PATIENCE = 10


def held_downloads(
    monkeypatch: pytest.MonkeyPatch, hold: dict[str, Callable[[], None]]
) -> list[str]:
    """Run `hold[url]` before each download of that link. Returns the links whose download
    started, in the order they started."""
    download = page.download
    started: list[str] = []

    def held(url: str, **options: Any) -> page.Download:
        started.append(url)
        if url in hold:
            hold[url]()
        return download(url, **options)

    monkeypatch.setattr(page, "download", held)
    return started


def waits_for(event: threading.Event) -> Callable[[], None]:
    def wait() -> None:
        assert event.wait(PATIENCE), "the downloads ran one by one"

    return wait


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_pages_photos_download_together_and_keep_their_page_order_and_skips(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    session_id: str,
    shampoo_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shop = firecrawl.shop
    marks = marks_of(firecrawl)
    marks["imgs"] += [
        hidden_picture(firecrawl, n, shown=True, x=1800 + 100 * n) for n in (40, 41, 42, 43)
    ]
    mark(firecrawl, marks)
    for n in (40, 42, 43):
        httpserver.expect_request(f"/cdn/hidden/{n}.png").respond_with_data(
            photo(100 + n, 300, 400), content_type="image/png"
        )
    httpserver.expect_request("/cdn/hidden/41.png").respond_with_data("", status=404)
    # The first photo and a failing one finish only once the last photo's download began:
    # one at a time, the first would wait for ever.
    last_began = threading.Event()
    hold = {
        f"{shop}/cdn/hidden/40.png": waits_for(last_began),
        f"{shop}/cdn/hidden/41.png": waits_for(last_began),
        f"{shop}/cdn/hidden/43.png": last_began.set,
    }
    started = held_downloads(monkeypatch, hold)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "pick_photos", shampoo_picked({"gallery_images": [8], "more_images": [40, 41, 42, 43]})
    )

    say(f"Make an ad for {shampoo_page_url}")

    assert f"{shop}/cdn/hidden/43.png" in started
    job = Job.objects.get()
    assert list(job.product.photos.values_list("source_url", flat=True)) == [
        f"{shop}{SHAMPOO_PHOTO_PATH}?v=1783623478",
        f"{shop}/cdn/hidden/40.png",
        f"{shop}/cdn/hidden/42.png",
        f"{shop}/cdn/hidden/43.png",
    ]
    # Each is labelled from its own file (#1689).
    assert [item.label for item in library_of(job)] == [LABELLED["label"]] * 4
    [skipped] = [
        text for _, text in recorded(api, session_id) if "couldn't be kept, so the ad" in text
    ]
    assert skipped.endswith(f"\n- {shop}/cdn/hidden/41.png: " + skip_reason(41, shop))


def skip_reason(n: int, shop: str) -> str:
    """Why the page read gives for a photo link that answers 404."""
    try:
        page.download(f"{shop}/cdn/hidden/{n}.png", max_bytes=1, what="product photo")
    except page.PageUnreadable as error:
        return str(error).rstrip(".") + "."
    raise AssertionError("the link downloaded")


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
@pytest.mark.parametrize("finishes_first", ["small", "full"])
def test_two_copies_of_one_picture_keep_the_larger_whichever_downloads_first(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    finishes_first: str,
) -> None:
    shop = firecrawl.shop
    small_url = f"{shop}/copies/small.png"
    full_url = f"{shop}/copies/full.png"
    marks = marks_of(firecrawl)
    marks["imgs"] += [
        hidden_picture(firecrawl, 40, src=small_url, shown=True, nw=280, nh=280),
        hidden_picture(firecrawl, 41, src=full_url, shown=True, nw=480, nh=480),
    ]
    mark(firecrawl, marks)
    full = product_photo(1)
    httpserver.expect_request("/copies/small.png").respond_with_data(
        png(full.resize((280, 280))), content_type="image/png"
    )
    httpserver.expect_request("/copies/full.png").respond_with_data(
        png(full), content_type="image/png"
    )
    # No official photos, which are kept whatever the picker picks (#1689).
    firecrawl.gives_no_shop_list()
    del firecrawl.product["data"]["product"]
    both_began = threading.Barrier(2, timeout=PATIENCE)
    first, second = (small_url, full_url) if finishes_first == "small" else (full_url, small_url)

    def finish_first() -> None:
        both_began.wait()

    def finish_second() -> None:
        both_began.wait()
        time.sleep(0.3)

    started = held_downloads(monkeypatch, {first: finish_first, second: finish_second})
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    answer = shampoo_picked({"gallery_images": [40, 41]})
    for picture in answer["pictures"]:
        picture["copy_group"] = 1
    fake_model.respond("pick_photos", answer)

    say(f"Make an ad for {shampoo_page_url}")

    assert {small_url, full_url} <= set(started)
    [kept] = Job.objects.get().product.photos.all()
    assert kept.source_url == full_url
    assert small_url in kept.copy_links


def test_up_to_12_photos_are_asked_about_at_once_and_answered_in_photo_order() -> None:
    in_flight = 0
    most = 0
    lock = threading.Lock()

    def ask(number: int) -> int:
        nonlocal in_flight, most
        with lock:
            in_flight += 1
            most = max(most, in_flight)
        time.sleep(0.05)
        with lock:
            in_flight -= 1
        return number * 10

    with threads.page_photo_answers(ask, list(range(30))) as answers:
        assert list(answers) == [number * 10 for number in range(30)]
    assert 3 < most <= 12
