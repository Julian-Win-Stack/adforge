"""Compare links through the Producer with Firecrawl and the models faked."""

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.db import connection
from django.db.models.signals import pre_save
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.tasks import restart_dead_producers, run_producer
from chat.models import Session
from gateway import service_limits
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ModelRequest
from jobs import firecrawl as firecrawl_service
from jobs import product_card
from jobs.models import Job, LibraryItem, Product, ProductPhoto

from .conftest import (
    KEEP_PAGE_TEXT,
    PUBLIC_ADDRESS,
    READABLE,
    FakeDns,
    FakeFirecrawl,
    ScriptedProducer,
    given_to_the_producer,
    paid_for,
    photo,
    shampoo_picked,
    signed_in_client,
)
from .test_plan_card import CARD, _the_card
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops
from .test_scene_step_lines import _line, _step

pytestmark = pytest.mark.django_db(transaction=True)


def _product_answer(link: str, name: str, text: str, pictures: list[str]) -> dict[str, Any]:
    product = {
        "@type": "Product",
        "name": name,
        "image": pictures,
        "offers": {
            "@type": "Offer",
            "price": "24",
            "priceCurrency": "USD",
            "availability": "https://schema.org/InStock",
        },
        "aggregateRating": {"ratingValue": "4.5", "reviewCount": 12},
    }
    return {
        "success": True,
        "data": {
            "metadata": {"url": link, "statusCode": 200},
            "rawHtml": (
                f'<script type="application/ld+json">{json.dumps(product)}</script>'
                f"<title>{name}</title><p>{text}</p>"
            ),
            "markdown": f"# {name}\n\n{text}",
        },
    }


@pytest.fixture
def product_links(
    firecrawl: FakeFirecrawl, httpserver: HTTPServer, shampoo_page_url: str
) -> list[str]:
    links = [httpserver.url_for(f"/products/mug-{n}") for n in (1, 3)]
    for n, link in zip((1, 3), links, strict=True):
        path = f"/mug-{n}.png"
        httpserver.expect_request(path).respond_with_data(photo(n), content_type="image/png")
        firecrawl.page_reads[link] = _product_answer(
            link, f"Stoneware Mug {n}", f"Holds {n} cups of coffee.", [httpserver.url_for(path)]
        )
    return [links[0], shampoo_page_url, links[1]]


@pytest.mark.parametrize("failed_draft", [False, True])
def test_first_turn_already_has_the_comparison_of_three_links_from_one_shop(
    failed_draft: bool,
    fake_model: FakeModel,
    say: Callable[..., None],
    product_links: list[str],
    session_id: str,
) -> None:
    if failed_draft:
        Job.start(Session.objects.get(pk=session_id), product_url=product_links[0])
    fake_model.respond("produce", turn(says="I recommend the shampoo. Which should I use?"))

    say("Which of these should I advertise?\n" + "\n".join(product_links))

    first = given_to_the_producer(1)
    [comparison] = [item for item in first if item.get("tool") == "compare_product_pages"]
    assert comparison["arguments"]["links"] == product_links
    assert all(link in comparison["result"] for link in product_links)
    assert "Stoneware Mug 3" in comparison["result"]
    assert ToolCall.objects.get(tool="compare_product_pages").answer == "made"
    assert not Product.objects.exclude(page_html_key="", page_text="").exists()


@pytest.mark.parametrize("reason", ["too-many", "different-sites", "invalid", "already-read"])
def test_links_outside_the_automatic_comparison_go_to_the_producer(
    reason: str,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    product_links: list[str],
    session_id: str,
) -> None:
    links = product_links[:2]
    if reason == "too-many":
        links = [f"{firecrawl.shop}/products/{number}" for number in range(6)]
    if reason == "different-sites":
        links[1] = "https://other.example/products/another-mug"
    if reason == "invalid":
        links[1] = "https://-invalid.example/products/another-mug"
    if reason == "already-read":
        job = Job.start(Session.objects.get(pk=session_id), product_url=product_links[0])
        job.product.page_text = "A stoneware mug."
        job.product.save(update_fields=["page_text"])
        # The app looked at them; the owner's words are for this chat, so no other one opens.
        kept = {"links": links, "use": "keep_here"}
        fake_model.respond("produce", turn(calls=[("look_at_links", kept)]))
    fake_model.respond("produce", turn(says="Which links would you like me to compare?"))

    say("Can you compare these?\n" + "\n".join(links))

    assert not ToolCall.objects.filter(tool="compare_product_pages").exists()
    assert firecrawl.requests == []
    assert any(item.get("by") == "user" for item in given_to_the_producer(1))


def test_a_pause_before_the_worker_starts_holds_automatic_comparison(
    monkeypatch: pytest.MonkeyPatch,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    product_links: list[str],
    api: APIClient,
    session_id: str,
) -> None:
    with monkeypatch.context() as queued:
        queued.setattr(run_producer, "delay", lambda *_: None)
        say("Can you compare these?\n" + "\n".join(product_links))
        paused = api.post(f"/api/sessions/{session_id}/pause/", {}, format="json")
        assert paused.json() == {"paused": True}

    fake_model.respond("produce", turn(says="Paused."))
    run_producer(session_id)

    assert not ToolCall.objects.filter(tool="compare_product_pages").exists()
    assert firecrawl.requests == []


def test_the_pick_is_visible_while_the_compared_page_is_checked_and_photos_are_read(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    product_links: list[str],
    api: APIClient,
    session_id: str,
) -> None:
    pick = "I chose the shampoo because its photos show the range of sizes."
    link = product_links[1]
    marked_started, release_marked, checked = Event(), Event(), Event()
    url = f"/api/sessions/{session_id}/messages/"
    read = ("read_page", {"link": link, "target_seconds": None})

    def wait_for_release() -> None:
        marked_started.set()
        assert release_marked.wait(25)

    def check(_: ModelRequest[Any]) -> dict[str, str]:
        checked.set()
        return READABLE

    def post_links() -> None:
        try:
            sent = signed_in_client().post(
                url,
                {"text": "Choose a product for me.\n" + "\n".join(product_links)},
                format="json",
            )
            assert sent.status_code == 201, sent.json()
        finally:
            connection.close()

    firecrawl.before_answer["marked"] = wait_for_release
    fake_model.answer_unscripted("check_page", check)
    fake_model.respond("pick_photos", shampoo_picked(), shampoo_picked())
    fake_model.respond(
        "produce", turn(says=pick, calls=[read]), turn(calls=[("show_plan_card", CARD)])
    )

    with ThreadPoolExecutor(max_workers=1) as workers:
        sent = workers.submit(post_links)
        try:
            assert marked_started.wait(25)
            assert pick in [message["text"] for message in api.get(url).json()]
            assert checked.wait(12), "Page check waited for the marked screenshot."
            assert not sent.done()
        finally:
            release_marked.set()
        sent.result(timeout=30)

    assert len(firecrawl.requests) == 5
    assert len(firecrawl.asked("page")) == 3
    assert not any(request.purpose == "write_first_reply" for request in fake_model.asked)
    assert _the_card(api, session_id)["buy"] == CARD["buy"]

    # Read the same link in a chat that has never compared it.
    other_id = api.post("/api/sessions/", {}, format="json").json()["id"]
    fake_model.respond("produce", turn(calls=[read]), turn(calls=[("show_plan_card", CARD)]))
    full_read = api.post(
        f"/api/sessions/{other_id}/messages/", {"text": "Read the page."}, format="json"
    )
    assert full_read.status_code == 201, full_read.json()
    assert len(firecrawl.requests) == 8
    assert len(firecrawl.asked("page")) == 4
    reused, fresh = (Job.objects.get(session_id=each) for each in (session_id, other_id))
    assert reused.product.page_text == fresh.product.page_text
    assert list(reused.product.photos.values_list("source_url", flat=True)) == list(
        fresh.product.photos.values_list("source_url", flat=True)
    )
    assert reused.product.photos.exists()
    assert product_card.card_of(reused) == product_card.card_of(fresh)


def test_a_compared_page_that_fails_the_full_check_is_fetched_fresh(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    product_links: list[str],
) -> None:
    link = product_links[1]
    fake_model.respond("produce", turn(says="The shampoo is my pick. Should I use it?"))
    say("Which product should I use?\n" + "\n".join(product_links))

    def rejected() -> dict[str, str]:
        original = firecrawl.page_read
        data = original["data"]
        firecrawl.page_reads[link] = {
            **original,
            "data": {**data, "rawHtml": "<p>Works for all hair types.</p>" + data["rawHtml"]},
        }
        return {"decision": "unreadable", "reason": "The page was a bot check."}

    fake_model.respond("check_page", rejected, READABLE)
    fake_model.respond("pick_photos", shampoo_picked())
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": None})]),
        turn(calls=[("show_plan_card", CARD)]),
    )
    say("Read the shampoo page.")

    chosen_reads = [request for request in firecrawl.asked("page") if request["url"] == link]
    assert len(chosen_reads) == 2
    assert chosen_reads[-1]["proxy"] == "enhanced"
    assert chosen_reads[-1]["maxAge"] == 0
    assert Product.objects.get().photos.exists()


@pytest.mark.parametrize("unreadable", [False, True])
def test_restarting_an_automatic_comparison_replays_its_saved_reads_and_model_answers(
    unreadable: bool,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    session_id: str,
    product_links: list[str],
) -> None:
    if unreadable:
        link = product_links[1]
        answer = _product_answer(link, "", "", [])
        answer["data"]["metadata"]["statusCode"] = 404
        firecrawl.page_reads[link] = answer
    paid_filters = 2 if unreadable else 3
    with (
        the_worker_stops(
            pre_save,
            ToolCall,
            when=lambda call: call.tool == "compare_product_pages" and call.finished,
        ),
        pytest.raises(WorkerStopped),
    ):
        say("Which product should I use?\n" + "\n".join(product_links))

    assert not ToolCall.objects.get(tool="compare_product_pages").finished
    assert not fake_model.turns_taken
    assert len(firecrawl.asked("page")) == 3
    assert paid_for().count("filter_page_text") == paid_filters

    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I recommend the shampoo. Which should I use?"))
    restart_dead_producers()

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert compared.finished
    if unreadable:
        assert "answered 404" in compared.result
    assert len(firecrawl.asked("page")) == 3
    assert paid_for().count("filter_page_text") == paid_filters
    assert any(item.get("tool") == "compare_product_pages" for item in given_to_the_producer(1))


def test_restarting_a_comparison_does_not_resubmit_the_page_that_was_in_flight(
    monkeypatch: pytest.MonkeyPatch,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    session_id: str,
    product_links: list[str],
    sentry_events: list[dict[str, Any]],
) -> None:
    interrupted = product_links[1]
    actual_read = firecrawl_service.read_page

    def interrupted_read(link: str, *, fresh: bool = False) -> dict[str, Any]:
        answer = actual_read(link, fresh=fresh)
        if link == interrupted:
            raise WorkerStopped
        return answer

    with monkeypatch.context() as during_read, pytest.raises(WorkerStopped):
        during_read.setattr(firecrawl_service, "read_page", interrupted_read)
        say("Which product should I use?\n" + "\n".join(product_links))

    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I recommend the mug. Which should I use?"))
    restart_dead_producers()

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert compared.finished
    assert "Stoneware Mug 1" in compared.result and "Stoneware Mug 3" in compared.result
    assert "Could not read this page" in compared.result
    assert len(firecrawl.asked("page")) == 3
    assert any(
        event["tags"].get("kind") == "comparison_page_read_interrupted"
        for event in sentry_events
        if event.get("tags")
    )

    fake_model.respond(
        "produce",
        turn(calls=[("compare_product_pages", {"links": product_links})]),
        turn(says="I was able to compare all three this time."),
    )
    say("Compare the products again.")

    assert [request["url"] for request in firecrawl.asked("page")].count(interrupted) == 2


@pytest.mark.parametrize("choose_with_link", [False, True], ids=["product-name", "link"])
def test_three_page_reads_are_compared_then_the_chosen_page_starts_the_ideas_card(
    producer: ScriptedProducer,
    firecrawl: FakeFirecrawl,
    product_links: list[str],
    api: APIClient,
    session_id: str,
    httpserver: HTTPServer,
    choose_with_link: bool,
) -> None:
    link = product_links[0]
    more_photos = [f"/mug-1-extra-{n}.png" for n in range(2, 10)]
    for n, path in enumerate(more_photos, 2):
        httpserver.expect_request(path).respond_with_data(photo(n), content_type="image/png")
    firecrawl.page_reads[link] = _product_answer(
        link,
        "Stoneware Mug 1",
        "Holds 1 cup of coffee.\n\nCustomers also bought a saucer.\n\nA buyer says it washes well.",
        ["/mug-1.png", *more_photos],
    )

    def classify(request: ModelRequest[Any]) -> dict[str, list[int]]:
        if request.handoff.model_dump()["page_url"] == link:
            return {"distractions": [3], "buyers_words": [4]}
        return KEEP_PAGE_TEXT

    producer.fake_model.answer_unscripted("filter_page_text", classify)
    producer.told(
        "Which of these should I advertise?\n" + "\n".join(product_links),
        "I recommend the shampoo. Which product do you want to go with?",
    )

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert compared.answer == "made"
    for number, link in enumerate(product_links, 1):
        assert f"Page {number}: {link}" in compared.result
        assert any(f"Page {number} {link}" in picture["label"] for picture in compared.pictures)
    assert "Holds 1 cup of coffee." in compared.result
    assert "Customers also bought a saucer." not in compared.result
    assert "Reviews and shopper Q&A:\nA buyer says it washes well." in compared.result
    assert "Stock:\nin stock" in compared.result and "Rating: 4.5; 12 reviews" in compared.result
    assert "24.00 USD" in compared.result
    assert any("1.8" in picture["label"] for picture in compared.pictures)
    assert not any("1.9" in picture["label"] for picture in compared.pictures)
    assert not any(request.path == more_photos[-1] for request, _ in httpserver.log)
    assert "This clarifying shampoo deeply cleanses" in compared.result
    assert "Holds 3 cups of coffee." in compared.result
    assert {request["url"] for request in firecrawl.asked("page")} == set(product_links)
    assert len(firecrawl.requests) == 3
    assert paid_for().count("filter_page_text") == 3
    assert not Product.objects.exists() and not Job.objects.exists()
    assert not ProductPhoto.objects.exists() and not LibraryItem.objects.exists()

    producer.fake_model.respond("check_page", READABLE)
    producer.fake_model.respond(
        "pick_photos", shampoo_picked({"gallery_images": [8], "more_images": []})
    )
    producer.told(
        f"Go with {product_links[1]}" if choose_with_link else "Go with the shampoo.",
        ("read_page", {"link": product_links[1], "target_seconds": None}),
        turn(calls=[("show_plan_card", CARD)]),
    )

    product = Product.objects.get()
    assert product.product_url == product_links[1]
    assert product.photos.exists()
    assert "Holds 1 cup of coffee." not in product.page_text
    assert Job.objects.count() == 1
    assert len(firecrawl.requests) == 5
    assert not any(request.purpose == "write_first_reply" for request in producer.fake_model.asked)
    assert _the_card(api, session_id)["buy"] == CARD["buy"]

    # Another compared page joins the product, its photos picked from the comparison's sheet.
    of_its_own = product.photos.count()
    producer.told(
        "Show the big mug together with it.",
        (
            "join_product_page",
            {"link": product_links[2], "photos": [{"photo": 1, "shows": "its front"}]},
        ),
        turn(says="They're one product now."),
    )
    joined = ToolCall.objects.get(tool="join_product_page")
    assert joined.answer == "made" and "Stoneware Mug 3" in joined.result
    product.refresh_from_db()
    assert product.product_url == product_links[1]
    assert [page["link"] for page in product.joined_pages] == [product_links[2]]
    assert product.photos.count() == of_its_own + 1
    assert len(firecrawl.requests) == 5


def test_an_unreadable_link_is_named_and_other_links_are_compared(
    producer: ScriptedProducer, firecrawl: FakeFirecrawl, product_links: list[str]
) -> None:
    gone = product_links[1]
    answer = _product_answer(gone, "", "", [])
    answer["data"]["metadata"]["statusCode"] = 404
    firecrawl.page_reads[gone] = answer

    producer.told("Compare these links.\n" + "\n".join(product_links), "I compared the mugs.")

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert f"Page 2: {gone}\nCould not read this page: {gone} answered 404" in compared.result
    assert "Stoneware Mug 1" in compared.result and "Stoneware Mug 3" in compared.result
    assert len(compared.pictures) == 2
    assert paid_for().count("filter_page_text") == 2
    assert len(firecrawl.requests) == 3
    assert not Product.objects.exists() and not Job.objects.exists()


def test_a_block_page_with_text_is_unreadable_after_one_classification(
    producer: ScriptedProducer, firecrawl: FakeFirecrawl, product_links: list[str]
) -> None:
    blocked = product_links[1]
    firecrawl.page_reads[blocked] = {
        "success": True,
        "data": {
            "metadata": {"url": blocked, "statusCode": 200},
            "rawHtml": "<title>Just a moment</title><p>Verify you are human</p>",
            "markdown": "# Just a moment\n\nVerify you are human",
        },
    }
    reason = "The shop showed a verification challenge."

    def classify(request: ModelRequest[Any]) -> dict[str, Any]:
        return {
            **KEEP_PAGE_TEXT,
            "unreadable_reason": reason
            if request.handoff.model_dump()["page_url"] == blocked
            else None,
        }

    producer.fake_model.answer_unscripted("filter_page_text", classify)
    producer.told("Compare these links.", ("compare_product_pages", {"links": product_links}))

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert f"Page 2: {blocked}\nCould not read this page: {reason}" in compared.result
    assert "Verify you are human" not in compared.result
    assert "Stoneware Mug 1" in compared.result and "Stoneware Mug 3" in compared.result
    assert paid_for() == ["filter_page_text"] * 3
    assert not Product.objects.exists() and not Job.objects.exists()


def test_comparison_matches_the_product_name_and_photos_to_the_page(
    producer: ScriptedProducer,
    firecrawl: FakeFirecrawl,
    product_links: list[str],
    httpserver: HTTPServer,
) -> None:
    link = product_links[0]
    canonical = httpserver.url_for("/canonical-mug-1")
    other = {
        "@type": "Product",
        "url": httpserver.url_for("/products/tea-pot"),
        "name": "Unrelated Tea Pot",
        "image": "/tea-pot.png",
    }
    chosen = {
        "@type": "Product",
        "url": canonical,
        "name": "Stoneware Mug 1",
        "image": "/mug-1.png",
    }
    firecrawl.page_reads[link]["data"]["rawHtml"] = (
        f'<script type="application/ld+json">{json.dumps([other, chosen])}</script>'
        f'<link rel="canonical" href="{canonical}"><title>Mug shop</title>'
    )

    producer.told("Compare these links.", ("compare_product_pages", {"links": product_links[:2]}))

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert f"Page 1: {link}\nProduct: Stoneware Mug 1" in compared.result
    assert "Unrelated Tea Pot" not in compared.result
    assert any(request.path == "/mug-1.png" for request, _ in httpserver.log)
    assert not any(request.path == "/tea-pot.png" for request, _ in httpserver.log)


def test_a_photo_redirect_without_a_location_keeps_the_pages_and_other_photos(
    producer: ScriptedProducer,
    firecrawl: FakeFirecrawl,
    product_links: list[str],
    httpserver: HTTPServer,
    sentry_events: list[dict[str, Any]],
) -> None:
    link = product_links[0]
    httpserver.expect_request("/broken-photo.png").respond_with_data("", status=302)
    firecrawl.page_reads[link] = _product_answer(
        link, "Stoneware Mug 1", "Holds one cup of coffee.", ["/broken-photo.png", "/mug-1.png"]
    )

    producer.told("Compare these links.", ("compare_product_pages", {"links": product_links[:2]}))

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert compared.answer == "made"
    assert "Holds one cup of coffee." in compared.result
    assert "This clarifying shampoo deeply cleanses" in compared.result
    assert len(compared.pictures) == 2
    assert any("1.2" in picture["label"] for picture in compared.pictures)
    assert any(
        event["tags"]["kind"] == "comparison_photos_skipped"
        and "/broken-photo.png" in event["extra"]["text"]
        for event in sentry_events
    )
    assert not Product.objects.exists() and not Job.objects.exists()


def test_private_links_are_refused_before_firecrawl_is_asked(
    producer: ScriptedProducer,
    firecrawl: FakeFirecrawl,
    product_links: list[str],
    dns: FakeDns,
) -> None:
    public = product_links[0]
    dns.records[urlsplit(public).hostname or "localhost"] = PUBLIC_ADDRESS
    dns.records["private.example"] = "10.0.0.10"
    private = "https://private.example/product"

    producer.told("Compare these links.", ("compare_product_pages", {"links": [public, private]}))

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert (
        f"Page 2: {private}\nCould not read this page: {private} leads to a private network address"
        in compared.result
    )
    assert "Stoneware Mug 1" in compared.result
    assert [body["url"] for body in firecrawl.requests] == [public]
    assert not Product.objects.exists()


@pytest.mark.parametrize(
    ("count", "why"),
    [
        (1, "comparison needs at least two links. Use read_page for a single link."),
        (6, "comparison takes up to 5 links, and you gave 6."),
    ],
)
def test_comparisons_outside_two_to_five_links_are_refused_before_fetching(
    producer: ScriptedProducer, firecrawl: FakeFirecrawl, count: int, why: str
) -> None:
    links = [f"{firecrawl.shop}/products/mug-{n}" for n in range(count)]
    producer.told("Compare these links.", ("compare_product_pages", {"links": links}))

    refused = ToolCall.objects.get(tool="compare_product_pages")
    assert refused.answer == "cant" and why in refused.result
    assert firecrawl.requests == []
    assert "filter_page_text" not in paid_for()
    assert not Product.objects.exists()


def test_comparison_keeps_the_existing_product_photos_and_library(
    page_read: str,
    producer: ScriptedProducer,
    product_links: list[str],
) -> None:
    before_product = Product.objects.values().get()
    before_jobs = list(Job.objects.values())
    before_photos = list(ProductPhoto.objects.values())
    before_library = list(LibraryItem.objects.values())

    producer.told("What about these products?", ("compare_product_pages", {"links": product_links}))

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert compared.answer == "made" and compared.pictures
    assert before_product["product_url"] == page_read
    assert Product.objects.values().get() == before_product
    assert list(Job.objects.values()) == before_jobs
    assert list(ProductPhoto.objects.values()) == before_photos
    assert list(LibraryItem.objects.values()) == before_library


def test_comparison_shows_one_step_while_waiting_for_shared_firecrawl_capacity(
    producer: ScriptedProducer,
    firecrawl: FakeFirecrawl,
    product_links: list[str],
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    settings.FIRECRAWL_CONCURRENCY = 1
    step = _step("Comparing the product pages")

    def compare() -> None:
        try:
            producer.told(
                "Compare these two links.\n" + "\n".join(product_links[:2]),
                "I compared the mug and shampoo.",
            )
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with service_limits.slot("firecrawl"):
            pending = pool.submit(compare)
            until = time.monotonic() + 15
            while time.monotonic() < until and _line(api, session_id) != step:
                time.sleep(0.05)
            assert _line(api, session_id) == step
            legacy = api.get(f"/api/sessions/{session_id}/messages/")
            assert json.loads(legacy.headers["X-Step-Line"]) == "Comparing the product pages"
            assert firecrawl.requests == []
        pending.result(timeout=30)

    assert sorted(request["url"] for request in firecrawl.requests) == sorted(product_links[:2])
    assert _line(api, session_id) is None


def test_a_refused_comparison_filter_keeps_the_page_text_without_creating_a_product(
    producer: ScriptedProducer,
    product_links: list[str],
    settings: Settings,
    sentry_events: list[dict[str, Any]],
) -> None:
    settings.OPENAI_TEXT_ON_AZURE = True
    refused = product_links[0]

    def classify(request: ModelRequest[Any]) -> dict[str, list[int]]:
        if request.handoff.model_dump()["page_url"] == refused:
            raise BlockedBySafetyFilter("blocked")
        return KEEP_PAGE_TEXT

    producer.fake_model.answer_unscripted("filter_page_text", classify)
    producer.told("Compare these links.", ("compare_product_pages", {"links": product_links[:2]}))

    compared = ToolCall.objects.get(tool="compare_product_pages")
    assert compared.answer == "made"
    assert "Holds 1 cups of coffee." in compared.result
    assert ModelCall.objects.filter(purpose="filter_page_text", tool_call=compared).count() == 2
    assert any(
        event["tags"]["kind"] == "page_text_filter_failed" and refused in event["extra"]["text"]
        for event in sentry_events
    )
    assert not Product.objects.exists() and not Job.objects.exists()
