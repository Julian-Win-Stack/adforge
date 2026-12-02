"""Compare links through the Producer with Firecrawl and the models faked."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.db import connection
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from agents.models import ToolCall
from gateway import service_limits
from gateway.fake import turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ModelRequest
from jobs.models import Job, LibraryItem, Product, ProductPhoto

from .conftest import (
    KEEP_PAGE_TEXT,
    PUBLIC_ADDRESS,
    READABLE,
    FakeDns,
    FakeFirecrawl,
    ScriptedProducer,
    paid_for,
    photo,
    shampoo_picked,
)
from .test_plan_card import CARD, _the_card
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
        ("compare_product_pages", {"links": product_links}),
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
    assert len(firecrawl.requests) == 6
    assert not any(request.purpose == "write_first_reply" for request in producer.fake_model.asked)
    assert _the_card(api, session_id)["buy"] == CARD["buy"]


def test_an_unreadable_link_is_named_and_other_links_are_compared(
    producer: ScriptedProducer, firecrawl: FakeFirecrawl, product_links: list[str]
) -> None:
    gone = product_links[1]
    answer = _product_answer(gone, "", "", [])
    answer["data"]["metadata"]["statusCode"] = 404
    firecrawl.page_reads[gone] = answer

    producer.told("Compare these links.", ("compare_product_pages", {"links": product_links}))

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
                "Compare these two links.",
                ("compare_product_pages", {"links": product_links[:2]}),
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
