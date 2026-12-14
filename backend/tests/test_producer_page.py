"""Reading the product page, driven through the chat. The producer's model is faked at the
gateway to call read_page, and each test checks what the tool handed back, what was stored
and what was paid for, with the shop served from a real local web server."""

import json
import logging
import re
import socket
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db import IntegrityError
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient
from werkzeug import Request, Response

from adforge import file_store, retry
from adforge.retry import OutsideServiceDown
from agents.models import ToolCall
from agents.producer import PAGE_NOT_OPENED, PASTE_IN_THE_PANEL
from chat.models import Attachment
from gateway.fake import DEFAULT_WHY, FakeModel, Outcome, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs.models import Job, Product
from jobs.notices import warnings_for_ad
from jobs.page import DECLARED_DATA_HEADING, for_model
from jobs.page_text import MAX_REVIEW_CHARS, MAX_REVIEWS, PRICES_HEADING
from jobs.work import NO_FIRECRAWL, keep_photo

from .conftest import (
    KEEP_PAGE_TEXT,
    LABELLED,
    MISSING_SHOP_LOGO,
    MUG_FRONT,
    MUG_SIDE,
    NO_CHOICES,
    NO_FACE,
    PRODUCT_PAGE,
    PUBLIC_ADDRESS,
    READABLE,
    SHAMPOO_PHOTO,
    SHAMPOO_PHOTO_PATH,
    FakeDns,
    FakeFirecrawl,
    checked_plan,
    developer_warnings,
    handoffs,
    labelled_by_the_call,
    openai_answer,
    openai_reply,
    openai_turn,
    paid_for,
    photo,
    picture,
    recorded,
    relabelled,
    results_of,
    shampoo_picked,
)

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def reading(fake_model: FakeModel, link: str, *then: tuple[str, dict[str, object]]) -> None:
    """Script the producer to read `link`, call each tool in `then`, then reply."""
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": None})]),
        *(turn(calls=[call]) for call in then),
        turn(says="Done."),
    )


def read_page_result() -> str:
    (result,) = results_of("read_page")
    return result


@pytest.fixture
def interrupt_first_page_save(monkeypatch: pytest.MonkeyPatch) -> None:
    save = file_store.save
    interrupted = False

    def save_after_interruption(name: str, data: bytes) -> str:
        nonlocal interrupted
        if name.endswith("/page.html") and not interrupted:
            interrupted = True
            raise OutsideServiceDown("The page file could not be stored.")
        return save(name, data)

    monkeypatch.setattr(file_store, "save", save_after_interruption)


# --- What is kept from the page ---------------------------------------------------------------


def _serve_mug(httpserver: HTTPServer, html: str) -> str:
    httpserver.expect_request("/products/selling-facts").respond_with_data(
        html, content_type="text/html; charset=utf-8"
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-side.png").respond_with_data(
        MUG_SIDE, content_type="image/png"
    )
    return httpserver.url_for("/products/selling-facts")


def test_the_producer_gets_whole_page_blocks_in_order_with_buyers_words_separate(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    top_bar = "Handmade. Never plated."
    description = "Size comparison beside a U.S. quarter on the [size chart](/size)."
    offer = "Buy two and save. Offer ends Tuesday."
    buyer = "I wear it every day."
    other_product = "Customers also bought: another pendant for $25."
    firecrawl.page_read["data"]["markdown"] = "\n\n".join(
        [top_bar, description, other_product, offer, buyer]
    )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", {"distractions": [3, 700], "buyers_words": [5, -2]})

    say(shampoo_page_url)

    given = ToolCall.objects.get(tool="read_page").result
    words, reviews = given.split("Reviews (buyers' words, separate from the shop's claims):\n")
    assert (
        words.index(top_bar)
        < words.index("Size comparison beside a U.S. quarter")
        < words.index(offer)
    )
    assert "Size comparison beside a U.S. quarter on the size chart." in words
    assert buyer in reviews
    assert buyer not in words and other_product not in given
    assert "Offers (the shop's own words)" not in given


def test_reviews_and_selling_facts_reach_the_producer_in_separate_sections(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    from .test_write_plan import free_plan_from

    bundle = "Buy 2 get 1 free, $79.98"
    guarantee = "60-day money-back guarantee"
    review = "I use the L_Regular mug every morning."
    question = "Can you stack two mugs on a shelf?"
    answer = "I stack mine in pairs."
    other_product = "Frequently bought together: Mug and Saucer Kit, $45."
    html = PRODUCT_PAGE.format(side="/cdn/mug-side.png").replace(
        "</body>",
        f"<p>A mug costs $24 today.</p><p>{bundle}</p><p>{guarantee}</p>"
        f"<p>{other_product}</p><p>{review}</p><p>{question} {answer}</p></body>",
    )
    html = html.replace(
        '"offers": {"@type": "Offer", "price": "24.00", "priceCurrency": "USD",\n'
        '                  "availability": "https://schema.org/InStock"}',
        '"offers": [{"@type": "Offer", "name": "Sage",'
        ' "availability": "https://schema.org/OutOfStock", "price": "24.00",'
        ' "priceCurrency": "USD", "priceValidUntil": "2027-01-03"},'
        ' {"@type": "Offer", "name": "Cream", "price": "24.00", "priceCurrency": "USD",'
        ' "availability": "https://schema.org/InStock"}],'
        ' "aggregateRating": {"ratingValue": "4.8", "reviewCount": 239},'
        ' "review": [{"@type": "Review", "reviewBody": "The handle feels lovely."}],'
        ' "subjectOf": [{"@type": "https://schema.org/Review", "description": "Testimonial."},'
        ' {"@type": ["WebPage", "QAPage"], "mainEntity": {"text": "Shopper Q and A."}},'
        ' {"@type": "WebPage", "description": "Care guide."}]',
    )
    link = _serve_mug(httpserver, html)
    reading(
        fake_model,
        link,
        ("write_plan", free_plan_from(checked_plan())),
        ("create_person", {}),
        ("run_planning_checks", NO_CHOICES),
    )
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", {"distractions": [8], "buyers_words": [9, 10]})

    say(f"Make an ad for {link}")

    given = ToolCall.objects.get(tool="read_page").result
    assert f"{bundle}\n{guarantee}" in given
    assert "A mug costs $24 today." in given
    assert "Stock:\nSage: out of stock\nCream: in stock" in given
    assert "Rating:\n4.8; 239 reviews" in given
    assert "Sale price ends" not in given
    assert "2027-01-03" not in given
    assert "2027-01-03" not in handoffs("check_page")[0]["page_text"]
    assert "sale_ends" not in Job.objects.get().product.selling_facts
    assert f"Reviews (buyers' words, separate from the shop's claims):\n{review}" in given
    assert f"{question} {answer}" in given
    assert other_product not in given

    facts = for_model(Job.objects.get().product.page_text)
    for offer in (bundle, guarantee):
        assert offer in facts
    for buyers_words in (
        review,
        "L Regular",
        question,
        answer,
        "The handle feels lovely.",
        "Testimonial.",
        "Shopper Q and A.",
    ):
        assert buyers_words not in facts
    assert "Care guide." in facts
    assert paid_for().count("filter_page_text") == 1


def test_a_page_with_no_selling_facts_shows_they_are_missing(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    html = PRODUCT_PAGE.format(side="/cdn/mug-side.png").replace(
        '"priceCurrency": "USD",\n                  "availability": "https://schema.org/InStock"',
        '"priceCurrency": "USD"',
    )
    link = _serve_mug(httpserver, html)
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", KEEP_PAGE_TEXT)

    say(f"Make an ad for {link}")

    given = ToolCall.objects.get(tool="read_page").result
    for heading in ("Stock", "Rating"):
        assert f"{heading}:\nnot on the page" in given
    assert "Hand-thrown, holds 350 ml, dishwasher safe." in given
    assert "Prices in the shop's own record of the product:\n24.00 USD" in given


def test_the_producer_sees_only_the_matched_products_option_prices_with_trailing_data(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    html = (
        PRODUCT_PAGE.format(side="/cdn/mug-side.png")
        .replace(
            '"name": "Stoneware Mug",', '"name": "Stoneware Mug", "url": "/products/selling-facts",'
        )
        .replace(
            '"offers": {"@type": "Offer", "price": "24.00", "priceCurrency": "USD",\n'
            '                  "availability": "https://schema.org/InStock"}',
            '"offers": [{"@type": "Offer", "name": "Sale offer", "price": "24.00", '
            '"itemOffered": {"name": "Sage"}, '
            '"priceCurrency": "USD", "priceValidUntil": "2027-01-03"}, '
            '{"@type": "Offer", "name": "Cream", "price": 35, "priceCurrency": "USD"}]',
        )
        .replace(
            "</script>",
            '{"@type": "Product", "name": "Trailing product", "offers": {"price": 99}}\n'
            " shopDataReady();\n</script>"
            '<script type="application/ld+json">'
            '{"@type": "Product", "name": "Different product", "url": "/products/another", '
            '"offers": {"price": 77, "priceCurrency": "USD"}}</script>',
            1,
        )
    )
    link = _serve_mug(httpserver, html)
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", KEEP_PAGE_TEXT)

    say(f"Make an ad for {link}")

    given = ToolCall.objects.get(tool="read_page").result
    assert f"{PRICES_HEADING}24.00 USD: Sage\n35.00 USD: Cream" in given
    assert "Trailing product" not in given and "shopDataReady" not in given
    assert "77.00 USD" not in given and "Different product" not in given
    assert "2027-01-03" not in given
    assert "2027-01-03" not in handoffs("check_page")[0]["page_text"]


def test_another_products_explicit_url_excludes_its_structured_selling_facts(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    html = (
        PRODUCT_PAGE.format(side="/cdn/mug-side.png")
        .replace(
            '"name": "Stoneware Mug",',
            '"name": "Stoneware Mug", "url": "/products/a-different-mug",'
            ' "aggregateRating": {"ratingValue": "3.1", "reviewCount": 2},',
        )
        .replace(
            '"availability": "https://schema.org/InStock"',
            '"availability": "https://schema.org/InStock", "priceValidUntil": "2027-01-03"',
        )
        .replace('"price": "24.00"', '"price": "77.00"')
    )
    link = _serve_mug(httpserver, html)
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {link}")

    given = ToolCall.objects.get(tool="read_page").result
    for heading in ("Stock", "Rating"):
        assert f"{heading}:\nnot on the page" in given
    assert "3.1" not in given
    assert "InStock" not in given
    assert "77.00 USD" not in given and PRICES_HEADING not in given


def test_product_group_offers_name_a_single_sold_out_sku_without_changing_price_selection(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    html = (
        PRODUCT_PAGE.format(side="/cdn/mug-side.png")
        .replace(
            '"@type": "Product", "name": "Stoneware Mug",',
            '"@type": "ProductGroup", "name": "Stoneware Mug", "url": "/products/selling-facts",'
            ' "hasVariant": [{"@type": "Product", "sku": "CREAM", "offers": {'
            ' "@type": "Offer", "price": "45.00",'
            ' "availability": "https://schema.org/OutOfStock"}}],',
        )
        .replace(',\n                  "availability": "https://schema.org/InStock"', "")
    )
    link = _serve_mug(httpserver, html)
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {link}")

    given = ToolCall.objects.get(tool="read_page").result
    assert "Stock:\nCREAM: out of stock" in given
    assert "Prices in the shop's own record" not in given
    assert "45.00" not in given


def test_the_reviews_the_producer_gets_are_capped_with_a_developer_notice(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
) -> None:
    long_review = ("I use this mug every morning. " * (MAX_REVIEW_CHARS // 20)).strip()
    reviews = [long_review, *(f"I bought order number {n}." for n in range(MAX_REVIEWS))]
    extra_html = "".join(f"<p>{review}</p>" for review in reviews)
    html = PRODUCT_PAGE.format(side="/cdn/mug-side.png").replace("</body>", extra_html + "</body>")
    link = _serve_mug(httpserver, html)
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "filter_page_text", {"distractions": [], "buyers_words": list(range(5, 5 + len(reviews)))}
    )

    say(f"Make an ad for {link}")

    given = ToolCall.objects.get(tool="read_page").result
    buyers_words = given.split("Reviews (buyers' words, separate from the shop's claims):\n")[1]
    kept = buyers_words.splitlines()[:MAX_REVIEWS]
    assert MAX_REVIEW_CHARS - 8 <= len(kept[0]) <= MAX_REVIEW_CHARS
    assert long_review.startswith(kept[0] + " ")
    assert kept[1:] == reviews[1:-1]
    assert long_review not in given and reviews[-1] not in given
    warning = "Of the buyer review entries, the page limits omitted 1 and shortened 1."
    assert any(warning in text for _, text in recorded(api, session_id))
    assert all(warning not in text for _, text in notices(api, session_id))


def test_the_page_text_and_the_html_exactly_as_served_are_kept(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    reading(fake_model, product_page_url)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {product_page_url}")

    job = Job.objects.get()
    assert "Stoneware Mug" in job.product.page_text_full
    assert "$24.00" in job.product.page_text_full
    assert "Hand-thrown, holds 350 ml, dishwasher safe." in job.product.page_text_full
    assert "tracking code" not in job.product.page_text_full
    # Stock is only in the page's structured data, never in the words a visitor sees.
    assert "InStock" in job.product.page_text_full
    check = ModelCall.objects.get(purpose="check_page")
    assert check.handoff["page_text"] == job.product.page_text_full
    # The full set of visible words stays in page order. The structured price is also
    # shown under the prices heading, separate from declared data such as stock.
    assert job.product.page_text.startswith(
        "Stoneware Mug | Kiln & Co\nStoneware Mug\n$24.00\n"
        "Hand-thrown, holds 350 ml, dishwasher safe."
    )
    words, _, declared = job.product.page_text.partition(DECLARED_DATA_HEADING)
    assert words.endswith(f"{PRICES_HEADING}24.00 USD")
    assert "24.00" not in declared and "priceCurrency" not in declared
    assert '"availability": "https://schema.org/InStock"' in job.product.page_text
    served = PRODUCT_PAGE.format(side=httpserver.url_for("/cdn/mug-side.png")).encode()
    assert file_store.read(job.product.page_html_key) == served


def test_a_long_page_still_hands_the_models_its_product_data(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    from .test_write_plan import free_plan_from

    # A page with 203,000 characters of reviews: more than the models are sent. The stock
    # is only in the structured data, which the page text puts after all the words.
    reviews = "<p>" + "Lovely mug, would buy again. " * 7_000 + "</p>"
    httpserver.expect_request("/products/long-mug").respond_with_data(
        PRODUCT_PAGE.format(side="/cdn/mug-side.png").replace("</body>", reviews + "</body>"),
        content_type="text/html; charset=utf-8",
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-side.png").respond_with_data(
        MUG_SIDE, content_type="image/png"
    )
    link = httpserver.url_for("/products/long-mug")
    reading(fake_model, link, ("write_plan", free_plan_from(checked_plan())))
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {link}")

    assert len(Job.objects.get().product.page_text_full) > 200_000
    sent = ModelCall.objects.get(purpose="check_page").handoff["page_text"]
    assert len(sent) <= 200_000
    assert sent.startswith("Stoneware Mug | Kiln & Co\nStoneware Mug\n$24.00")
    assert '"availability": "https://schema.org/InStock"' in sent
    # The product's own text keeps its declared data however long the page was.
    planned_from = ToolCall.objects.get(tool="read_page").result
    assert '"availability": "https://schema.org/InStock"' in planned_from


DESCRIBED = "Keeps your coffee hot for a whole hour."


@pytest.mark.parametrize(
    ("head", "body", "declared"),
    [
        (f'<meta property="og:description" content="{DESCRIBED}">', "", ""),
        (f'<meta name="description" content="{DESCRIBED}">', "", ""),
        # Declared data describing the mug otherwise doesn't stand in for the shop's words.
        (f'<meta property="og:description" content="{DESCRIBED}">', "", "Hand-thrown."),
        (f'<meta property="og:description" content="{DESCRIBED}">', "", DESCRIBED),
        (f'<meta property="og:description" content="{DESCRIBED}">', DESCRIBED, ""),
    ],
    ids=["og", "meta", "declared differs", "declared same", "on the page"],
)
def test_only_visible_and_declared_descriptions_reach_the_producer(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    head: str,
    body: str,
    declared: str,
) -> None:
    from .test_write_plan import free_plan_from

    described = PRODUCT_PAGE.format(side="/cdn/mug-side.png").replace("</head>", f"{head}</head>")
    if body:
        described = described.replace("</body>", f"<p>{body}</p></body>")
    if declared:
        described = described.replace(
            '"name": "Stoneware Mug",', f'"name": "Stoneware Mug", "description": "{declared}",'
        )
    httpserver.expect_request("/products/described-mug").respond_with_data(
        described, content_type="text/html; charset=utf-8"
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-side.png").respond_with_data(
        MUG_SIDE, content_type="image/png"
    )
    link = httpserver.url_for("/products/described-mug")
    reading(fake_model, link, ("write_plan", free_plan_from(checked_plan())))
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {link}")

    planned_from = ToolCall.objects.get(tool="read_page").result
    assert planned_from.count(DESCRIBED) == (body == DESCRIBED or declared == DESCRIBED)


def test_the_page_check_is_recorded_with_its_cost_time_outcome_and_judgement(
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reading(fake_model, product_page_url)
    fake_model.respond("check_page", READABLE)
    # The gateway reads its clock when a call starts, then again when the answer arrives:
    # the producer's first turn, the page check, then its second turn.
    clock = iter([0.0, 1.0, 100.0, 100.25, 200.0, 201.0])
    monkeypatch.setattr("gateway.gateway.time", SimpleNamespace(monotonic=lambda: next(clock)))

    say(f"Make an ad for {product_page_url}")

    call = ModelCall.objects.get(purpose="check_page")
    assert (call.model, call.outcome, call.attempt) == ("gpt-5-mini", "succeeded", 1)
    # 1,000 input tokens at $0.25 per million plus 100 output tokens at $2.00 per million.
    assert call.cost_usd == Decimal("0.000450")
    assert call.duration_ms == 250
    assert (call.decision, call.reason) == ("readable", READABLE["reason"])
    assert "Stoneware Mug" in call.handoff["page_text"]
    assert call.tool_call == ToolCall.objects.get(tool="read_page")
    assert str(call.session_id) == session_id


def test_a_link_that_redirects_says_which_page_was_actually_read(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    # Shops often send a removed product's link somewhere else, like a category page.
    httpserver.expect_request("/products/old-mug").respond_with_data(
        "", status=301, headers={"Location": "/products/mug"}
    )
    old_link = httpserver.url_for("/products/old-mug")
    reading(fake_model, old_link)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {old_link}")

    result = read_page_result()
    assert f"and read {product_page_url}." in result
    assert f"The link led to {product_page_url}, so that is the page read." in result
    assert ModelCall.objects.get(purpose="check_page").handoff["page_url"] == product_page_url


# --- Links that can't be read -------------------------------------------------------------------


def _serve_missing_page(httpserver: HTTPServer, *_: object) -> None:
    httpserver.expect_request("/products/mug").respond_with_data("not found", status=404)


def _serve_huge_page(
    httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setattr("jobs.page.MAX_PAGE_BYTES", 100)
    httpserver.expect_request("/products/mug").respond_with_data(
        PRODUCT_PAGE.format(side="/cdn/mug-side.png"), content_type="text/html"
    )


def _serve_page_at_a_private_address(
    httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    # The test shop is served from this machine, like localhost.
    settings.FETCH_PRIVATE_ADDRESSES = False
    httpserver.expect_request("/products/mug").respond_with_data(
        PRODUCT_PAGE.format(side="/cdn/mug-side.png"), content_type="text/html"
    )


def _serve_redirect_loop(httpserver: HTTPServer, *_: object) -> None:
    httpserver.expect_request("/products/mug").respond_with_data(
        "", status=302, headers={"Location": "/products/mug"}
    )


@pytest.mark.parametrize(
    ("serve_link", "why", "requests_made"),
    [
        pytest.param(
            _serve_missing_page,
            "{url} answered 404 NOT FOUND, so trying again won't help.",
            1,
            id="a missing page, not tried again",
        ),
        pytest.param(
            _serve_huge_page,
            "{url} is too big to be a product page, at over 100 bytes.",
            1,
            id="too big to be a product page",
        ),
        pytest.param(
            _serve_page_at_a_private_address,
            "{url} leads to a private network address, which is never fetched.",
            0,
            id="a private network address, never fetched",
        ),
        pytest.param(
            _serve_redirect_loop,
            "{url} redirected more than 10 times.",
            11,  # The link itself, then 10 redirects followed.
            id="a redirect loop",
        ),
    ],
)
def test_a_link_that_cant_be_read_says_why_and_pays_for_nothing(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    serve_link: Callable[[HTTPServer, pytest.MonkeyPatch, Settings], None],
    why: str,
    requests_made: int,
) -> None:
    serve_link(httpserver, monkeypatch, settings)
    link = httpserver.url_for("/products/mug")
    reading(fake_model, link)

    say(f"Make an ad for {link}")

    assert read_page_result() == (
        f"Failed: the page couldn't be read: {why.format(url=link)} {PASTE_IN_THE_PANEL}"
    )
    assert len(httpserver.log) == requests_made
    assert paid_for() == []


@pytest.mark.parametrize("private_addresses_blocked", [True, False])
def test_a_link_to_a_website_that_doesnt_exist_is_looked_up_once_and_not_read(
    fake_model: FakeModel,
    dns: FakeDns,
    say: Callable[..., None],
    settings: Settings,
    private_addresses_blocked: bool,
) -> None:
    settings.FETCH_PRIVATE_ADDRESSES = not private_addresses_blocked
    link = "https://shopp.example/products/mug"  # A typo: no such website.
    reading(fake_model, link)

    say(f"Make an ad for {link}")

    assert read_page_result() == (
        "Failed: the page couldn't be read: shopp.example doesn't exist, so the link can't be "
        "opened. "
        f"Check it for typos. {PASTE_IN_THE_PANEL}"
    )
    assert dns.lookups == ["shopp.example"]
    assert paid_for() == []


def test_a_link_that_redirects_to_a_private_network_address_is_not_followed(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    dns: FakeDns,
    say: Callable[..., None],
) -> None:
    dns.records["localhost"] = PUBLIC_ADDRESS  # The shop passes the check...
    dns.records["127.0.0.1"] = "127.0.0.1"  # ...and sends us to this machine's own admin.
    admin_url = f"http://127.0.0.1:{httpserver.port}/internal/admin"
    httpserver.expect_request("/old-mug").respond_with_data(
        "", status=302, headers={"Location": admin_url}
    )
    httpserver.expect_request("/internal/admin").respond_with_data("the admin's secrets")
    link = httpserver.url_for("/old-mug")
    reading(fake_model, link)

    say(f"Make an ad for {link}")

    assert read_page_result() == (
        f"Failed: the page couldn't be read: {admin_url} leads to a private network address, "
        "which is "
        f"never fetched. {PASTE_IN_THE_PANEL}"
    )
    assert [request.path for request, _ in httpserver.log] == ["/old-mug"]
    assert paid_for() == []


# --- Outside services that are down ---------------------------------------------------------


def test_a_shop_that_is_briefly_down_is_tried_again(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    httpserver.expect_oneshot_request("/products/mug").respond_with_data("busy", status=503)
    reading(fake_model, product_page_url)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {product_page_url}")

    assert read_page_result().endswith("Kept 2 product photos.")
    page_requests = [request for request, _ in httpserver.log if request.path == "/products/mug"]
    assert len(page_requests) == 2


def test_a_shop_that_stays_down_is_tried_three_times_and_the_tool_says_why(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    httpserver.expect_request("/products/mug").respond_with_data("busy", status=503)
    link = httpserver.url_for("/products/mug")
    reading(fake_model, link)

    say(f"Make an ad for {link}")

    assert read_page_result() == (
        "Failed: an outside service stayed down after several tries "
        f"({link} answered 503 SERVICE UNAVAILABLE)."
    )
    assert len(httpserver.log) == 3
    assert paid_for() == []


def test_a_shop_whose_name_lookup_keeps_failing_is_tried_three_times(
    fake_model: FakeModel, dns: FakeDns, say: Callable[..., None]
) -> None:
    # The name exists, but the lookup service is having a moment: that can pass.
    dns.records["shop.example"] = socket.gaierror(
        socket.EAI_AGAIN, "Temporary failure in name resolution"
    )
    link = "https://shop.example/products/mug"
    reading(fake_model, link)

    say(f"Make an ad for {link}")

    assert read_page_result().startswith(
        f"Failed: an outside service stayed down after several tries ({link} could not be "
        "looked up:"
    )
    assert dns.lookups == ["shop.example"] * 3


def test_a_model_provider_that_is_briefly_down_is_tried_again_and_each_try_is_recorded(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    reading(fake_model, product_page_url)
    fake_model.respond("check_page", OutsideServiceDown("503 from the provider"), READABLE)

    say(f"Make an ad for {product_page_url}")

    assert read_page_result().endswith("Kept 2 product photos.")
    calls = ModelCall.objects.filter(purpose="check_page").order_by("attempt")
    assert [(call.attempt, call.outcome) for call in calls] == [(1, "failed"), (2, "succeeded")]
    assert "503 from the provider" in calls[0].error


def test_a_model_provider_that_stays_down_leaves_the_page_to_be_read_again_later(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    reading(fake_model, product_page_url)
    fake_model.respond("check_page", *[OutsideServiceDown("503 from the provider")] * 3)
    say(f"Make an ad for {product_page_url}")

    assert read_page_result() == (
        "Failed: an outside service stayed down after several tries (The model provider was "
        "still down after 3 tries: 503 from the provider)."
    )
    assert ModelCall.objects.filter(purpose="check_page", outcome="failed").count() == 3
    # Nothing marked the job as failed: once the provider is back, the page is read.
    assert Job.objects.get().status == "queued"

    reading(fake_model, product_page_url)
    fake_model.respond("check_page", READABLE)
    say("Try again")
    assert results_of("read_page")[1].endswith("Kept 2 product photos.")


# --- Through Firecrawl: only this product's text ---------------------------------------------

# Passages as the saved Firecrawl Markdown gives them. The row promoting another product
# runs from its heading through its buy button, numbered 13 to 17 in the fixture.
ON_THE_PAGE = (
    "This clarifying shampoo deeply cleanses away dirt, oil and product buildup with apple "
    "cider vinegar while keratin helps strengthen hair."
)
PAGE_WROTE = (
    "This concentrated shampoo with apple cider vinegar will deeply cleanse away dirt, oil, "
    "and impurities."
)
SHAMPOO_FILTERED = {"distractions": [13, 14, 15, 16, 17], "buyers_words": []}


def notices(api: APIClient, session_id: str) -> list[tuple[str, str]]:
    """Every notice in the chat, oldest first: its level and what it says."""
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    return [
        (message["level"], message["text"]) for message in messages if message["role"] == "notice"
    ]


# The shampoo's other gallery photos on the local shop: I10, which the page offers at several
# sizes, and I15. I23 is the "Pairs Well With" conditioner's photo.
SPLASH_PATH = "/cdn/shop/files/Detox_Shampoo_PDP_Asset_Thumbnail_Hover.jpg"
SPLASH, SPLASH_SMALL = photo(10, 1296, 1600), photo(10, 180, 222)
LATHER_PATH = "/cdn/shop/files/Detox_Shampoo_PDP_Asset_Image_Carousel_1.jpg"
LATHER = photo(15)
CONDITIONER_PATH = (
    "/s/files/1/1043/7322/files/Update_2_FineHairCondtioner_260611-17-23_Site_Asset_PDP_"
    "Product_Thumbnail_1440x1780_15_400x400.jpg"
)


# The shampoo's official photo, the one its page declares: kept first whatever the picker
# picks (#1689).
OFFICIAL_PHOTO = "{shop}" + SHAMPOO_PHOTO_PATH + "?v=1783623478"


def serve_the_other_photos(httpserver: HTTPServer) -> None:
    def splash(request: Request) -> Response:
        small = "width" in request.args
        return Response(SPLASH_SMALL if small else SPLASH, content_type="image/png")

    httpserver.expect_request(SPLASH_PATH).respond_with_handler(splash)
    httpserver.expect_request(LATHER_PATH).respond_with_data(LATHER, content_type="image/png")
    httpserver.expect_request(CONDITIONER_PATH).respond_with_data(
        photo(23), content_type="image/png"
    )


def test_a_product_page_leaves_out_its_cross_sells(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    serve_the_other_photos(httpserver)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", SHAMPOO_FILTERED)
    # I16 is a thumbnail of I8's photo.
    fake_model.respond(
        "pick_photos", shampoo_picked({"gallery_images": [8, 10, 16], "more_images": [15]})
    )

    say(f"Make an ad for {shampoo_page_url}")

    assert read_page_result().endswith("Kept 3 product photos.")
    job = Job.objects.get()
    # Gallery first, each at its biggest size, the copy kept once, and not the conditioner.
    shop = firecrawl.shop
    assert [
        (photo.source_url, file_store.read(photo.file)) for photo in job.product.photos.all()
    ] == [
        (f"{shop}{SHAMPOO_PHOTO_PATH}?v=1783623478", SHAMPOO_PHOTO),
        (f"{shop}{SPLASH_PATH}?v=1782764654", SPLASH),
        (f"{shop}{LATHER_PATH}?v=1782764664", LATHER),
    ]
    # The picker saw the screenshot top to bottom, then the official photo in a grid: the
    # shop's own list, the photo the page declares, stands in for Firecrawl's record (#1689).
    (picker,) = ModelCall.objects.filter(purpose="pick_photos")
    assert [image["label"] for image in picker.images] == [
        "Part 1 of 3 (from 0 px down the page):",
        "Part 2 of 3 (from 1200 px down the page):",
        "Part 3 of 3 (from 2400 px down the page):",
        "Official photos: R1 (each labelled in its black bar)",
    ]
    # Each official photo is named by its link, cut to 120 characters.
    assert (
        picker.handoff["official_photos"]
        == (f"R1: {firecrawl.shop}{SHAMPOO_PHOTO_PATH}?v=1783623478&width=1920"[:124])
    )
    assert "Detox Clarifying Hair Shampoo" in picker.handoff["page_title"]
    assert 'I23: alt="An ivory OUAI Fine Hair Conditioner' in picker.handoff["numbered_pictures"]
    assert "links to /products/fine-hair-conditioner" in picker.handoff["numbered_pictures"]
    # The intact description stays in order. The prices from the shop's record follow it.
    words, heading, declared = job.product.page_text.partition(DECLARED_DATA_HEADING)
    assert words.index(ON_THE_PAGE) < words.index(PAGE_WROTE) < words.index(PRICES_HEADING)
    assert words.endswith(
        PRICES_HEADING + "34.00 USD: Full Size (10 fl oz)\n16.00 USD: Travel Size (3 fl oz)"
    )
    # The declared data keeps all but its price: only the record's prices count.
    assert heading and '"brand"' in declared and "price" not in declared.casefold()
    # The product the page says pairs well with this one is on the page, and not in its text.
    assert "Fine Hair Conditioner" in job.product.page_text_full
    assert "Fine Hair Conditioner" not in job.product.page_text
    # The full page text, kept for debugging, keeps the declared price.
    assert '"price": 34.0' in job.product.page_text_full.partition(DECLARED_DATA_HEADING)[2]
    # Firecrawl read the page, so the shop itself was only asked for the photos.
    assert firecrawl.asked("page") == [
        {"url": shampoo_page_url, "formats": ["markdown", "rawHtml"], "timeout": 300_000}
    ]
    assert "/products/detox-shampoo" not in [request.path for request, _ in httpserver.log]
    assert len(firecrawl.asked("marked")) == len(firecrawl.asked("product")) == 1
    assert (
        file_store.read(job.product.page_html_key)
        == firecrawl.page_read["data"]["rawHtml"].encode()
    )
    # Each numbered block has image links removed and text links shortened to their paths.
    (given,) = handoffs("filter_page_text")
    assert given["product"] == "Detox Clarifying Hair Shampoo"
    assert given["page_url"] == shampoo_page_url
    blocks = "\n".join(given["blocks"].values())
    assert "![" not in blocks and ".jpg" not in blocks
    assert "[TRAVEL (3 OZ)](/products/detox-shampoo-travel)" in blocks
    assert "[Fine Hair Conditioner](/products/fine-hair-conditioner)" in blocks
    # Each kept photo is labelled from its own file (#1689). The official photo shares its
    # link with a page picture, so it keeps the picker's face note and needs no call of its own.
    assert sorted(paid_for(including_card=False)) == [
        "check_page",
        "filter_page_text",
        "label_photo",
        "label_photo",
        "label_photo",
        "pick_photos",
    ]
    assert notices(api, session_id) == []
    assert [warning["kind"] for warning in developer_warnings(job)] == [
        "labelled_from_file",
        "shop_logo_missing",
    ]


def _firecrawl_is_down(firecrawl: FakeFirecrawl, monkeypatch: pytest.MonkeyPatch) -> str:
    firecrawl.answers_first(503, "Service unavailable", times=3)
    return "Firecrawl answered 503: Service unavailable"


def _the_shop_is_down_for_firecrawl(
    firecrawl: FakeFirecrawl, monkeypatch: pytest.MonkeyPatch
) -> str:
    firecrawl.page_read["data"]["metadata"]["statusCode"] = 503
    return "the shop answered Firecrawl 503"


def _firecrawl_times_out(firecrawl: FakeFirecrawl, monkeypatch: pytest.MonkeyPatch) -> str:
    # Waiting the real 330 seconds would make the test too slow.
    monkeypatch.setattr("jobs.firecrawl.HTTP_TIMEOUT_SECONDS", 0.1)
    firecrawl.takes_seconds = 0.3
    return "timed out after 5 min"


@pytest.mark.parametrize(
    ("goes_wrong", "tries"),
    [
        pytest.param(_firecrawl_is_down, 3, id="Firecrawl itself stays down"),
        pytest.param(_the_shop_is_down_for_firecrawl, 1, id="the shop was down for Firecrawl"),
        # Firecrawl already waited 5 minutes for the page: asking again would wait as long.
        pytest.param(_firecrawl_times_out, 1, id="Firecrawl times out"),
    ],
)
def test_firecrawl_being_down_reads_the_page_plainly_and_says_so(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    goes_wrong: Callable[[FakeFirecrawl, pytest.MonkeyPatch], str],
    tries: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    why = goes_wrong(firecrawl, monkeypatch)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {shampoo_page_url}")

    assert len(firecrawl.asked("page")) == tries
    # The photos are still picked off Firecrawl's marked screenshot.
    assert "Kept 1 product photo." in read_page_result()
    job = Job.objects.get()
    # The words a visitor sees, from the plain download, the record's prices, and the
    # declared data without its price.
    assert f"{ON_THE_PAGE}\n" in job.product.page_text
    words, heading, declared = job.product.page_text.partition(DECLARED_DATA_HEADING)
    assert f"{PRICES_HEADING}34.00 USD: Full Size (10 fl oz)" in words
    assert heading and "price" not in declared.casefold()
    # Only recorded for the developer: the shop owner's chat doesn't show it.
    assert notices(api, session_id) == []
    assert recorded(api, session_id) == [
        (
            "problem",
            f"Firecrawl couldn't open the page ({why}). Read it with the plain download "
            "instead, so text that needs JavaScript or sits in closed tabs may be missing from "
            "the ad.",
        ),
        relabelled(1),
        MISSING_SHOP_LOGO,
    ]


def test_a_record_with_no_price_takes_the_one_price_the_page_declares(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    # The record has the product's options but no price for any of them; the page declares
    # one price, written as a range from it to itself.
    for variant in firecrawl.product["data"]["product"]["variants"]:
        del variant["price"]
    full_size, travel_size = firecrawl.product["data"]["product"]["variants"]
    full_size["availability"] = {"inStock": False, "text": "Out of stock"}
    del travel_size["availability"]
    html = firecrawl.page_read["data"]["rawHtml"]
    single = (
        '"offers": {"@type": "AggregateOffer", "lowPrice": 24.99, "highPrice": "24.99", '
        '"priceCurrency": "USD", "offerCount": 3, "offers": ['
        '{"@type": "Offer", "sku": "FG-0793-B-00", "availability": "https://schema.org/InStock"},'
        '{"@type": "Offer", "name": "Gift pack", "availability": "https://schema.org/OutOfStock"}]}'
    )
    firecrawl.page_read["data"]["rawHtml"] = re.sub(r'"offers": \[[^\]]*\]', single, html)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {shampoo_page_url}")

    given = ToolCall.objects.get(tool="read_page").result
    assert "Stock:\nFull Size (10 fl oz): out of stock\nTravel Size (3 fl oz): in stock" in given
    assert "Gift pack: out of stock" in given
    words, heading, declared = Job.objects.get().product.page_text.partition(DECLARED_DATA_HEADING)
    # Under the record's prices heading, where the planner reads a price from, once.
    assert words.endswith(f"{PRICES_HEADING}24.99 USD")
    assert heading and "24.99" not in declared


def test_without_a_firecrawl_key_the_page_is_read_plainly_and_says_so(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    settings: Settings,
) -> None:
    settings.FIRECRAWL_API_KEY = ""
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {shampoo_page_url}")

    assert firecrawl.requests == []
    assert "Kept 1 product photo." in read_page_result()
    assert f"{ON_THE_PAGE}\n" in Job.objects.get().product.page_text
    # Only recorded for the developer: the shop owner's chat doesn't show it.
    assert notices(api, session_id) == []
    assert recorded(api, session_id) == [
        ("problem", NO_FIRECRAWL),
        ("info", labelled_by_the_call(1)),
        MISSING_SHOP_LOGO,
    ]


def test_a_page_the_shop_answers_firecrawl_404_for_cant_be_read_and_isnt_downloaded_plainly(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    # Firecrawl answers 200 even when the shop didn't: the shop's answer is in the metadata.
    firecrawl.page_read["data"]["metadata"]["statusCode"] = 404
    reading(fake_model, shampoo_page_url)

    say(f"Make an ad for {shampoo_page_url}")

    assert read_page_result() == (
        f"Failed: the page couldn't be read: {shampoo_page_url} answered 404 Not Found, so trying "
        f"again won't help. {PASTE_IN_THE_PANEL}"
    )
    assert "/products/detox-shampoo" not in [request.path for request, _ in httpserver.log]
    assert paid_for() == []
    # The page panel's notice: test_unreadable_page.py.
    assert [text for _, text in notices(api, session_id)] == [PAGE_NOT_OPENED]


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(OutsideServiceDown("503 from the provider"), id="outage"),
        pytest.param(BlockedBySafetyFilter("content filter"), id="safety refusal"),
        pytest.param({"distractions": ["not a number"], "buyers_words": []}, id="invalid reply"),
    ],
)
def test_a_failed_text_filter_keeps_the_whole_page_and_records_why(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    failure: Outcome,
) -> None:
    words = "Shampoo, 10 fl oz.\n\nThe buyer wrote: I use it every day.\n\nShop the range."
    firecrawl.page_read["data"]["markdown"] = words
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", failure, failure, failure)

    say(f"Make an ad for {shampoo_page_url}")

    assert "Kept 1 product photo." in read_page_result()
    given = ToolCall.objects.get(tool="read_page").result
    assert words in given and "Reviews (buyers' words" not in given
    job = Job.objects.get()
    assert job.product.page_html_key and job.product.page_reviews == []
    warnings = warnings_for_ad(job)
    assert len([w for w in warnings if w["kind"] == "page_text_filter_failed"]) == 1
    assert (
        "problem",
        next(w["text"] for w in warnings if w["kind"] == "page_text_filter_failed"),
    ) in recorded(api, session_id)
    assert not any("Removing distractions" in text for _, text in notices(api, session_id))


def test_a_private_address_is_refused_before_firecrawl_is_asked(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    dns: FakeDns,
    say: Callable[..., None],
) -> None:
    dns.records["localhost"] = "127.0.0.1"  # The shop is on this machine.
    reading(fake_model, shampoo_page_url)

    say(f"Make an ad for {shampoo_page_url}")

    assert read_page_result() == (
        f"Failed: the page couldn't be read: {shampoo_page_url} leads to a private network "
        "address, "
        f"which is never fetched. {PASTE_IN_THE_PANEL}"
    )
    assert firecrawl.requests == []
    assert len(httpserver.log) == 0


def test_a_page_read_again_doesnt_pay_for_the_text_filter_or_picker_twice(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    session_id: str,
    say: Callable[..., None],
) -> None:
    # The page's photo can't be used, so the page isn't read yet and is read again when asked.
    httpserver.expect_request(SHAMPOO_PHOTO_PATH).respond_with_data(
        "<html>Gone</html>", content_type="text/html"
    )
    link = httpserver.url_for("/products/detox-shampoo")
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": None})]),
        turn(says="That page has no photo of your shampoo I can use."),
        turn(calls=[("read_page", {"link": link, "target_seconds": None})]),
        turn(says="It still has no photo I can use."),
    )
    # Script replies only needed if the page is wrongly paid for again.
    fake_model.respond("check_page", READABLE, READABLE)
    fake_model.respond("filter_page_text", SHAMPOO_FILTERED, SHAMPOO_FILTERED)
    say(f"Make an ad for {link}")

    say("Try it again")

    assert len(results_of("read_page")) == 2
    assert sorted(paid_for(including_card=False)) == [
        "check_page",
        "filter_page_text",
        "pick_photos",
    ]
    # Each of Firecrawl's three calls was made once.
    assert len(firecrawl.requests) == 3
    no_photo = (
        "problem",
        "I couldn't find a photo of your product on the page. Attach one and I'll make the ad.",
    )
    assert notices(api, session_id).count(no_photo) == 2


# --- Through Firecrawl: only this product's photos -------------------------------------------

DECLARED_INSTEAD = (
    "Used the photos the page declares for search engines instead, which may include other "
    "products' photos and miss some of this one's."
)


def test_a_failed_screenshot_falls_back_to_the_declared_photos(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    firecrawl.answers_first(400, "Actions failed", call="marked")
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", SHAMPOO_FILTERED)

    say(f"Make an ad for {shampoo_page_url}")

    # The two declared sizes of the shampoo's photo serve identical bytes.
    assert "Kept 1 product photo." in read_page_result()
    assert ON_THE_PAGE in Job.objects.get().product.page_text
    assert "pick_photos" not in paid_for()
    # Only recorded for the developer: the shop owner's chat doesn't show it.
    assert notices(api, session_id) == []
    assert recorded(api, session_id) == [
        (
            "problem",
            "Firecrawl couldn't take the page's marked screenshot (Firecrawl answered 400: "
            "Actions failed), so this product's photos couldn't be picked off it. "
            + DECLARED_INSTEAD,
        ),
        # The picker never saw the declared photo: a separate call labels it.
        ("info", labelled_by_the_call(1)),
        MISSING_SHOP_LOGO,
    ]


def _no_record(firecrawl: FakeFirecrawl) -> None:
    del firecrawl.product["data"]["product"]


def _record_call_fails(firecrawl: FakeFirecrawl) -> None:
    firecrawl.answers_first(400, "Product extraction failed", call="product")


@pytest.mark.parametrize(
    ("goes_wrong", "notice"),
    [
        pytest.param(
            _no_record,
            (
                "info",
                "Firecrawl found no record of the product on the page, as on many pages, so "
                "the picker had no official gallery photos to add.",
            ),
            id="no record",
        ),
        pytest.param(
            _record_call_fails,
            (
                "problem",
                "Firecrawl couldn't get the shop's record of the product (Firecrawl answered "
                "400: Product extraction failed), so the picker had no official gallery photos "
                "to add.",
            ),
            id="the record call fails",
        ),
    ],
)
def test_a_page_with_no_product_record_is_picked_without_one(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    goes_wrong: Callable[[FakeFirecrawl], None],
    notice: tuple[str, str],
) -> None:
    # The shop gives no gallery list of its own either.
    firecrawl.gives_no_shop_list()
    goes_wrong(firecrawl)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {shampoo_page_url}")

    assert "Kept 1 product photo." in read_page_result()
    (picker,) = ModelCall.objects.filter(purpose="pick_photos")
    assert picker.handoff["official_photos"] == "(none)"
    assert [image["label"] for image in picker.images] == [
        "Part 1 of 3 (from 0 px down the page):",
        "Part 2 of 3 (from 1200 px down the page):",
        "Part 3 of 3 (from 2400 px down the page):",
    ]
    # Only recorded for the developer: the shop owner's chat doesn't show it.
    assert notices(api, session_id) == []
    assert recorded(api, session_id) == [notice, relabelled(1), MISSING_SHOP_LOGO]
    # With no record the price is the one the page declares.
    assert (
        f"{PRICES_HEADING}34.00 USD{DECLARED_DATA_HEADING}" in Job.objects.get().product.page_text
    )


@pytest.mark.parametrize(
    ("picker_answers", "why"),
    [
        pytest.param(
            [OutsideServiceDown("503 from the provider")] * 3,
            "Picking this product's photos off the page failed (The model provider was still "
            "down after 3 tries: 503 from the provider). ",
            id="the picker fails",
        ),
        pytest.param(
            # Shown with the official photo's grid, then without it.
            [BlockedBySafetyFilter("content_policy_violation")] * 2,
            "Picking this product's photos off the page failed (content_policy_violation). ",
            id="the model's safety filter blocks even the screenshot",
        ),
        pytest.param(
            [shampoo_picked({"gallery_images": [], "more_images": []})],
            "The photo picker found no photo of this product on the page. ",
            id="it picks nothing",
        ),
        pytest.param(
            # The logo isn't numbered, and there is no I99 on the page.
            [shampoo_picked({"gallery_images": [99], "more_images": []})],
            "The photo picker found no photo of this product on the page. ",
            id="it picks only numbers that aren't on the page",
        ),
    ],
)
def test_a_picker_that_fails_or_picks_nothing_falls_back_to_the_declared_photos(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    picker_answers: list[Outcome],
    why: str,
) -> None:
    # Neither the shop nor Firecrawl lists the product's photos: official photos are kept
    # whatever the picker answers (#1689), so only a page without them falls back.
    firecrawl.gives_no_shop_list()
    _no_record(firecrawl)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", *picker_answers)

    say(f"Make an ad for {shampoo_page_url}")

    assert "Kept 1 product photo." in read_page_result()
    shop = firecrawl.shop
    # The photo the page declares in its og:image.
    [photo] = Job.objects.get().product.photos.all()
    assert photo.source_url == f"{shop}{SHAMPOO_PHOTO_PATH}?v=1783623478"
    # Only recorded for the developer: the shop owner's chat doesn't show it.
    assert notices(api, session_id) == []
    assert recorded(api, session_id) == [
        (
            "info",
            "Firecrawl found no record of the product on the page, as on many pages, so the "
            "picker had no official gallery photos to add.",
        ),
        ("problem", why + DECLARED_INSTEAD),
        ("info", labelled_by_the_call(1)),
        MISSING_SHOP_LOGO,
    ]


@pytest.mark.parametrize(
    ("picked", "official", "kept_paths", "notice"),
    [
        pytest.param(
            {"gallery_images": [8, 10], "more_images": [15]},
            True,
            [f"{SHAMPOO_PHOTO_PATH}?v=1783623478"],
            "2 product photos picked off the page couldn't be kept, so the ad is made without "
            "them; the rest were kept:",
            id="the rest are kept",
        ),
        pytest.param(
            {"gallery_images": [10, 15]},
            # Official photos are kept whatever the picker picks (#1689): only a page without
            # them falls back to the photo it declares, here its og:image.
            False,
            [f"{SHAMPOO_PHOTO_PATH}?v=1783623478"],
            "None of the 2 product photos picked off the page could be kept. " + DECLARED_INSTEAD,
            id="all fail, so the declared photos are used instead",
        ),
    ],
)
def test_picked_photos_that_wont_download_are_named_and_the_rest_or_the_declared_ones_kept(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    picked: dict[str, list[int]],
    official: bool,
    kept_paths: list[str],
    notice: str,
) -> None:
    if not official:
        firecrawl.gives_no_shop_list()
        _no_record(firecrawl)
    httpserver.expect_request(SPLASH_PATH).respond_with_data("Not here", status=404)
    httpserver.expect_request(LATHER_PATH).respond_with_data(
        "<html>Summer sale!</html>", content_type="text/html"
    )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({**picked}))

    say(f"Make an ad for {shampoo_page_url}")

    assert "Kept 1 product photo." in read_page_result()
    shop = firecrawl.shop
    assert [photo.source_url for photo in Job.objects.get().product.photos.all()] == [
        f"{shop}{path}" for path in kept_paths
    ]
    splash, lather = f"{shop}{SPLASH_PATH}?v=1782764654", f"{shop}{LATHER_PATH}?v=1782764664"
    # Only recorded for the developer: the shop owner's chat doesn't show it.
    assert notices(api, session_id) == []
    assert recorded(api, session_id)[(not official) :] == [
        (
            "problem",
            f"{notice}\n"
            f"- {splash}: {splash} answered 404 NOT FOUND, so trying again won't help.\n"
            f"- {lather}: It came back as text/html, not a PNG, JPEG, WebP or GIF image.",
        ),
        # A separate call labels the declared photo; a kept one is labelled again from its file.
        ("info", labelled_by_the_call(1)) if DECLARED_INSTEAD in notice else relabelled(1),
        MISSING_SHOP_LOGO,
    ]


def test_a_record_that_arrives_when_the_page_is_read_again_is_shown_to_the_picker(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    interrupt_first_page_save: None,
) -> None:
    # The first read gets no record, then storage fails before the page is kept. The shop
    # gives no gallery list of its own.
    firecrawl.gives_no_shop_list()
    firecrawl.answers_first(400, "Product extraction failed", call="product")
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    say(f"Make an ad for {shampoo_page_url}")

    reading(fake_model, shampoo_page_url)
    say("Try again")

    first, again = ModelCall.objects.filter(purpose="pick_photos").order_by("created_at")
    assert first.handoff["official_photos"] == "(none)"
    assert again.handoff["official_photos"].startswith("R1: ")
    assert [image["label"] for image in again.images][-1] == (
        "Official photos: R1 (each labelled in its black bar)"
    )


def test_more_than_50_picked_photos_keeps_the_first_50(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    # 55 more numbered pictures, I100 to I154, each a photo of its own.
    returns = firecrawl.marked["data"]["actions"]["javascriptReturns"]
    marks = json.loads(returns[3]["value"])
    marks["imgs"] += [
        {"n": n, "src": f"{firecrawl.shop}/cdn/many/{n}.png", "srcset": "", "alt": "", "href": ""}
        for n in range(100, 155)
    ]
    returns[3]["value"] = json.dumps(marks)
    httpserver.expect_request(re.compile(r"/cdn/many/\d+\.png")).respond_with_handler(
        lambda request: Response(
            photo(int(request.path.split("/")[-1].split(".")[0])), content_type="image/png"
        )
    )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    # The gallery is numbered after the rest of the page here: it still comes first.
    gallery, more = list(range(130, 155)), list(range(100, 130))
    fake_model.respond(
        "pick_photos", shampoo_picked({"gallery_images": gallery, "more_images": more})
    )

    say(f"Make an ad for {shampoo_page_url}")

    assert read_page_result().endswith("Kept 50 product photos.")
    kept = [photo.source_url for photo in Job.objects.get().product.photos.all()]
    # The shop's own photo first, then the page's in order.
    assert kept == [
        OFFICIAL_PHOTO.format(shop=firecrawl.shop),
        *(f"{firecrawl.shop}/cdn/many/{n}.png" for n in [*gallery, *more][:49]),
    ]


def test_a_picture_under_100_px_on_a_side_is_never_offered_to_the_picker(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    # I200 is 99 px wide at its biggest, I201 100 px on each side.
    returns = firecrawl.marked["data"]["actions"]["javascriptReturns"]
    marks = json.loads(returns[3]["value"])
    marks["imgs"] += [
        {
            "n": n,
            "src": f"{firecrawl.shop}/cdn/sized/{n}.png",
            "srcset": "",
            "alt": "",
            "href": "",
            "nw": width,
            "nh": 120,
            "w": width,
            "h": 120,
        }
        for n, width in [(200, 99), (201, 100)]
    ]
    returns[3]["value"] = json.dumps(marks)
    httpserver.expect_request("/cdn/sized/201.png").respond_with_data(
        photo(201, 100, 120), content_type="image/png"
    )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    # A picker that names the small picture anyway, off the screenshot.
    fake_model.respond(
        "pick_photos", shampoo_picked({"gallery_images": [200, 201], "more_images": []})
    )

    say(f"Make an ad for {shampoo_page_url}")

    (picker,) = ModelCall.objects.filter(purpose="pick_photos")
    assert "I200:" not in picker.handoff["numbered_pictures"]
    assert "I201:" in picker.handoff["numbered_pictures"]
    kept = [photo.source_url for photo in Job.objects.get().product.photos.all()]
    assert kept == [
        OFFICIAL_PHOTO.format(shop=firecrawl.shop),
        f"{firecrawl.shop}/cdn/sized/201.png",
    ]


def test_a_picture_of_unknown_size_is_measured_and_never_offered_to_the_picker_if_small(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    # The page reader can't see the size of a CSS background or a picture not loaded yet: it
    # says 0 by 0. I300 is the gallery's "next" arrow, 50 by 36 px; I301 a real photo.
    returns = firecrawl.marked["data"]["actions"]["javascriptReturns"]
    marks = json.loads(returns[3]["value"])
    marks["imgs"] += [
        {
            "n": n,
            # Its biggest size, the link without Shopify's size, isn't there: the link as the
            # page gives it is measured instead.
            "src": f"{firecrawl.shop}/cdn/shop/files/unsized-{n}_200x.png",
            "srcset": "",
            "alt": "",
            "href": "",
            "nw": 0,
            "nh": 0,
            "w": 0,
            "h": 0,
        }
        for n in (300, 301, 302)
    ]
    returns[3]["value"] = json.dumps(marks)
    httpserver.expect_request("/cdn/shop/files/unsized-300_200x.png").respond_with_data(
        photo(300, 50, 36), content_type="image/png"
    )
    httpserver.expect_request("/cdn/shop/files/unsized-301.png").respond_with_data(
        photo(301, 400, 300), content_type="image/png"
    )
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    # A picker that names the arrow anyway, off the screenshot.
    fake_model.respond(
        "pick_photos", shampoo_picked({"gallery_images": [300, 301], "more_images": []})
    )

    say(f"Make an ad for {shampoo_page_url}")

    (picker,) = ModelCall.objects.filter(purpose="pick_photos")
    assert "I300:" not in picker.handoff["numbered_pictures"]
    assert "I301:" in picker.handoff["numbered_pictures"]
    # I302 can't be fetched at either link: of unknown size still, it is listed, as before.
    assert "I302:" in picker.handoff["numbered_pictures"]
    kept = [photo.source_url for photo in Job.objects.get().product.photos.all()]
    assert kept == [
        OFFICIAL_PHOTO.format(shop=firecrawl.shop),
        f"{firecrawl.shop}/cdn/shop/files/unsized-301.png",
    ]
    # Nothing is said too small after the download.
    job = Job.objects.get()
    assert not [w for w in warnings_for_ad(job) if "too small" in w["text"]]


# Firecrawl's answer when more than a minute's worth of requests were asked for.
RATE_LIMITED = (
    "Rate limit exceeded. Consumed (req/min): 34, Remaining (req/min): 0. Upgrade your plan at "
    "https://firecrawl.dev/pricing for increased rate limits or please retry after {}s, resets "
    "at Mon Oct 05 2026 12:00:00 GMT+0000"
)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Every wait longer than nothing, oldest first, without waiting."""
    waited: list[float] = []

    def wait(seconds: float) -> None:
        if seconds:
            waited.append(seconds)

    # Observe service-requested retry waits, independently of admission polling.
    monkeypatch.setattr("jobs.firecrawl.time", SimpleNamespace(sleep=wait))
    return waited


@pytest.mark.parametrize(
    ("times", "error", "headers", "waited"),
    [
        # It didn't say how long to wait: a minute is waited, as the limit is per minute.
        pytest.param(1, "Rate limit exceeded", {}, [60], id="once, not saying how long"),
        # Longer than the ordinary retries for a busy service last.
        pytest.param(
            5,
            RATE_LIMITED.format(25),
            {"Retry-After": "25"},
            [25] * 5,
            id="five times, saying 25 seconds each time",
        ),
    ],
)
def test_firecrawl_saying_too_many_requests_is_tried_again_after_the_wait_it_says_or_a_minute(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    waits: list[float],
    times: int,
    error: str,
    headers: dict[str, str],
    waited: list[float],
) -> None:
    firecrawl.answers_first(429, error, times=times, headers=headers)
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", SHAMPOO_FILTERED)

    say(f"Make an ad for {shampoo_page_url}")

    assert "Kept 1 product photo." in read_page_result()
    assert len(firecrawl.asked("page")) == times + 1
    assert waits == waited
    assert ON_THE_PAGE in Job.objects.get().product.page_text
    assert notices(api, session_id) == []


def test_firecrawl_down_for_a_while_is_asked_again_after_as_long_as_it_says(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.RETRY_DELAYS_SECONDS = [5.0, 20.0]
    slept: list[float] = []
    monkeypatch.setattr(retry, "_sleep", slept.append)
    firecrawl.answers_first(503, "Service unavailable", headers={"Retry-After": "30"})
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", SHAMPOO_FILTERED)

    say(f"Make an ad for {shampoo_page_url}")

    assert "Kept 1 product photo." in read_page_result()
    # The first wait is the page's; the photos fetched after it wait on their own.
    assert slept[0] == 30.0
    assert notices(api, session_id) == []


def test_the_screenshot_and_the_record_wait_out_a_rate_limit_too(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
    waits: list[float],
) -> None:
    # No Retry-After: the wait is read from the error.
    firecrawl.answers_first(429, RATE_LIMITED.format(40), times=4, call="marked")
    firecrawl.answers_first(429, RATE_LIMITED.format(40), times=4, call="product")
    reading(fake_model, shampoo_page_url)
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", SHAMPOO_FILTERED)

    say(f"Make an ad for {shampoo_page_url}")

    assert "Kept 1 product photo." in read_page_result()
    assert len(firecrawl.asked("marked")) == len(firecrawl.asked("product")) == 5
    assert waits == [40] * 8
    (picking,) = ModelCall.objects.filter(purpose="pick_photos")
    assert picking.handoff["official_photos"].startswith("R1: ")
    assert notices(api, session_id) == []


# --- The page's photos ------------------------------------------------------------------------


def _serve_banner_page(httpserver: HTTPServer, _: pytest.MonkeyPatch) -> None:
    httpserver.expect_request("/cdn/bad").respond_with_data(
        "<html>Summer sale!</html>", content_type="text/html"
    )


def _serve_heic_photo(httpserver: HTTPServer, _: pytest.MonkeyPatch) -> None:
    httpserver.expect_request("/cdn/bad").respond_with_data(
        b"\x00\x00\x00\x18ftypheic", content_type="image/heic"
    )


def _serve_huge_photo(httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("jobs.page.MAX_PHOTO_BYTES", 400)
    httpserver.expect_request("/cdn/bad").respond_with_data(
        b"\x89PNG" + b"0" * 600, content_type="image/png"
    )


def _serve_tiny_photo(httpserver: HTTPServer, _: pytest.MonkeyPatch) -> None:
    httpserver.expect_request("/cdn/bad").respond_with_data(
        picture(99, 120, (143, 170, 140)), content_type="image/png"
    )


def _serve_down_photo_host(httpserver: HTTPServer, _: pytest.MonkeyPatch) -> None:
    httpserver.expect_request("/cdn/bad").respond_with_data("busy", status=503)


@pytest.mark.parametrize(
    ("serve_bad_photo", "why_skipped"),
    [
        pytest.param(
            _serve_banner_page,
            "It came back as text/html, not a PNG, JPEG, WebP or GIF image.",
            id="not an image",
        ),
        pytest.param(
            _serve_heic_photo,
            "It came back as image/heic, not a PNG, JPEG, WebP or GIF image.",
            id="an image models can't read",
        ),
        pytest.param(
            _serve_huge_photo,
            "{url} is too big to be a product photo, at over 400 bytes.",
            id="too big",
        ),
        pytest.param(
            _serve_down_photo_host,
            "{url} answered 503 SERVICE UNAVAILABLE.",
            id="its server stays down",
        ),
        pytest.param(
            _serve_tiny_photo,
            "It's only 99 by 120 px, too small to be a product photo.",
            id="under 100 px on a side",
        ),
    ],
)
def test_a_photo_that_cant_be_used_is_skipped_with_its_reason_and_the_rest_are_kept(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    serve_bad_photo: Callable[[HTTPServer, pytest.MonkeyPatch], None],
    why_skipped: str,
) -> None:
    bad_url = httpserver.url_for("/cdn/bad")
    good_url = httpserver.url_for("/cdn/mug-front.png")
    # 292 bytes: small enough to be kept when the too-big case lowers the limit to 400.
    good_photo = picture(100, 100, (143, 170, 140))
    httpserver.expect_request("/products/mug").respond_with_data(
        f'<html><head><meta property="og:image" content="{bad_url}">'
        f'<meta property="og:image" content="{good_url}"></head>'
        "<body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        good_photo, content_type="image/png"
    )
    serve_bad_photo(httpserver, monkeypatch)
    link = httpserver.url_for("/products/mug")
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {link}")

    assert (
        f"Kept 1 product photo.\nSkipped 1 photo:\n- {bad_url}: {why_skipped.format(url=bad_url)}"
        in read_page_result()
    )
    photos = Job.objects.get().product.photos.all()
    assert [(photo.source_url, file_store.read(photo.file)) for photo in photos] == [
        (good_url, good_photo)
    ]


def test_a_kept_photo_still_tiny_at_its_full_size_is_recorded_for_the_developer(
    api: APIClient,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    session_id: str,
) -> None:
    # Ticket #477: a shop whose full size the app can't ask for sends its thumbnail.
    photo_url = httpserver.url_for("/cdn/mug-front.png")
    httpserver.expect_request("/products/mug").respond_with_data(
        f'<html><head><meta property="og:image" content="{photo_url}"></head>'
        "<body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        picture(300, 200, (143, 170, 140)), content_type="image/png"
    )
    link = httpserver.url_for("/products/mug")
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {link}")

    told = f"Page photo 1 is only 300x200 pixels after asking for its full size: {photo_url}"
    assert ("info", told) in recorded(api, session_id)
    assert told not in [message for _, message in notices(api, session_id)]


def test_a_photo_link_to_a_private_network_address_is_never_fetched(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    dns: FakeDns,
    say: Callable[..., None],
) -> None:
    dns.records["localhost"] = PUBLIC_ADDRESS
    dns.records["127.0.0.1"] = "127.0.0.1"
    photo_url = f"http://127.0.0.1:{httpserver.port}/cdn/secret.png"
    httpserver.expect_request("/products/mug").respond_with_data(
        f'<html><head><meta property="og:image" content="{photo_url}"></head>'
        "<body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    httpserver.expect_request("/cdn/secret.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    link = httpserver.url_for("/products/mug")
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)

    say(f"Make an ad for {link}")

    assert (
        f"- {photo_url}: {photo_url} leads to a private network address, which is never fetched."
    ) in read_page_result()
    assert [request.path for request, _ in httpserver.log] == ["/products/mug"]
    assert not Job.objects.get().product.photos.exists()


def _a_page_and_a_message(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None], *calls: Outcome
) -> None:
    """The mug's page is read, then the shop owner sends two photos: the producer calls
    `calls` in turn."""
    httpserver.expect_request("/products/mug").respond_with_data(
        "<html><body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    link = httpserver.url_for("/products/mug")
    reading(fake_model, link)
    fake_model.respond("check_page", READABLE)
    say(f"Make an ad for {link}")
    fake_model.respond("produce", *calls, turn(says="Got them."))
    say(
        "Here's our mug, and use our own kitchen from the second photo",
        ("front.png", MUG_FRONT),
        ("kitchen.png", MUG_SIDE),
    )


def test_a_kitchen_reference_is_not_added_as_product_evidence(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    _a_page_and_a_message(
        fake_model,
        httpserver,
        say,
        turn(
            calls=[
                (
                    "use_photos",
                    {
                        "photos": [
                            {"photo": 1, "shows": "the product"},
                            {"photo": 2, "shows": "something else"},
                        ]
                    },
                )
            ]
        ),
    )

    assert "Added 1" in results_of("use_photos")[-1]
    (kept,) = Job.objects.get().product.photos.all()
    assert kept.file == Attachment.objects.order_by("position").first().file  # type: ignore[union-attr]


def test_classifying_an_attachment_keeps_existing_product_photo_records(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    both = [{"photo": 1, "shows": "the product"}, {"photo": 2, "shows": "the product"}]
    _a_page_and_a_message(
        fake_model, httpserver, say, turn(calls=[("use_photos", {"photos": both})])
    )
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "use_photos",
                    {
                        "photos": [
                            {"photo": 1, "shows": "the product"},
                            {"photo": 2, "shows": "something else"},
                        ]
                    },
                )
            ]
        ),
        turn(says="I see."),
    )

    say("Oh, the second one is our kitchen.")

    assert results_of("use_photos")[-1] == (
        "Added 0 of the shop owner's photos. The job now has 2 product photos. Owner photo 2 "
        "was already saved in the Product photos."
    )


def test_an_early_presenter_photo_needs_no_resend_and_stays_out_of_the_product_library(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    httpserver.expect_request("/products/mug").respond_with_data(
        "<html><body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    link = httpserver.url_for("/products/mug")
    fake_model.respond("check_page", READABLE)
    reading(
        fake_model,
        link,
        ("create_person", {"photo": 2}),
        (
            "use_photos",
            {
                "photos": [
                    {"photo": 1, "shows": "the product"},
                    {"photo": 2, "shows": "something else"},
                ]
            },
        ),
    )
    say(
        f"Make an ad for {link}. Use the person in the second photo as the presenter.",
        ("mug.png", MUG_FRONT),
        ("presenter.png", MUG_SIDE),
    )
    job = Job.objects.get()
    [product] = job.product.photos.all()
    portrait = job.produced.get(kind="portrait")
    assert file_store.read(product.file) == MUG_FRONT
    assert file_store.read(portrait.file) == MUG_SIDE
    assert "send it with a note" not in results_of("use_photos")[-1]
    assert "draw_person" not in paid_for()


@pytest.mark.parametrize(
    ("photos", "refused"),
    [
        (
            [
                {"photo": 1, "shows": "the product"},
                {"photo": 2, "shows": "the product"},
                {"photo": 3, "shows": "the product"},
            ],
            "the chat has owner photos 1 to 2: name the selected photos once, by number.",
        ),
        (
            [
                {"photo": 1, "shows": "the product"},
                {"photo": 1, "shows": "something else"},
                {"photo": 2, "shows": "the product"},
            ],
            "the chat has owner photos 1 to 2: name the selected photos once, by number.",
        ),
    ],
    ids=["no such photo", "one said twice"],
)
def test_product_photos_must_be_named_once_from_the_owner_attachments(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    photos: list[dict[str, object]],
    refused: str,
) -> None:
    _a_page_and_a_message(
        fake_model, httpserver, say, turn(calls=[("use_photos", {"photos": photos})])
    )

    assert results_of("use_photos") == [f"Refused: {refused} Nothing was done."]
    assert not Job.objects.get().product.photos.exists()


def test_photos_the_user_attaches_are_kept_from_position_1_with_no_source_link(
    fake_model: FakeModel, httpserver: HTTPServer, say: Callable[..., None]
) -> None:
    httpserver.expect_request("/products/mug").respond_with_data(
        "<html><body><h1>Stoneware Mug</h1><p>$24.00</p></body></html>",
        content_type="text/html",
    )
    link = httpserver.url_for("/products/mug")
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

    say("Here are two photos of it", ("front.png", MUG_FRONT), ("side.png", MUG_SIDE))

    assert results_of("use_photos") == [
        "Added 2 of the shop owner's photos. The job now has 2 product photos."
    ]
    photos = list(Job.objects.get().product.photos.all())
    assert [(photo.position, photo.source_url) for photo in photos] == [(1, ""), (2, "")]
    # The photos are the ones the user attached, kept where the chat stored them.
    attached = Attachment.objects.order_by("position").values_list("file", flat=True)
    assert [photo.file for photo in photos] == list(attached)
    assert [file_store.read(photo.file) for photo in photos] == [MUG_FRONT, MUG_SIDE]


def test_a_job_cant_keep_two_photos_at_the_same_position() -> None:
    # The backstop to a read run again starting its photos over: two photos stored under
    # one number would show the planner "Photo 1" twice. No chat path reaches it.
    job = Job.objects.create(
        product=Product.objects.create(product_url="https://shop.example/products/mug")
    )
    keep_photo(job, 1, MUG_FRONT, "image/png", source_url="https://shop.example/front.png")

    with pytest.raises(IntegrityError, match='unique constraint "one_photo_per_position"'):
        keep_photo(job, 1, MUG_SIDE, "image/png", source_url="https://shop.example/side.png")


# --- Through the real OpenAI code ----------------------------------------------------------


def test_the_real_openai_code_sends_the_page_and_reads_back_the_judgement(
    api: APIClient,
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    from .test_write_plan import free_plan_from

    read_page = {"link": product_page_url, "target_seconds": None, "why": DEFAULT_WHY}
    openai_server(
        openai_turn("", ("call_1", "read_page", read_page)),
        openai_answer(READABLE),
        openai_answer(KEEP_PAGE_TEXT),
        openai_answer(NO_FACE),
        openai_answer(NO_FACE),
        # Each declared photo is labelled for the library.
        openai_answer(LABELLED),
        openai_answer(LABELLED),
        openai_turn("", ("call_2", "write_plan", free_plan_from(checked_plan(why=DEFAULT_WHY)))),
        openai_turn("Here's the plan."),
    )

    say(f"Make an ad for {product_page_url}")

    assert READABLE["reason"] in read_page_result()
    fetched = api.get(f"/api/jobs/{Job.objects.get().pk}/").json()
    assert [(scene["number"], scene["line"]) for scene in fetched["scenes"]] == [
        (
            1,
            "Meet the Stoneware Mug from Kiln & Co for your favourite tea.",
        ),
        (
            2,
            "Hand-thrown, holds 350 ml, and dishwasher safe for all your everyday drinks.",
        ),
        (
            3,
            "Yours for $24.00, get your Stoneware Mug from Kiln & Co today.",
        ),
    ]
    _, check, _, _, _, _, _, _, producer = [
        request.get_json() for request, _ in httpserver.log if request.path == "/v1/responses"
    ]
    [planned] = [
        item["output"]
        for item in producer["input"]
        if item.get("type") == "function_call_output" and item["call_id"] == "call_2"
    ]
    assert isinstance(planned, str)
    assert planned.startswith("Saved 3 scenes with a total scene length of 15 seconds.")
    assert check["model"] == "gpt-5-mini"
    assert json.loads(check["input"])["page_url"] == product_page_url
    assert "Stoneware Mug" in json.loads(check["input"])["page_text"]
    assert check["text"]["format"]["type"] == "json_schema"
    tools = {tool["name"]: tool for tool in producer["tools"]}
    assert "scenes" in tools["write_plan"]["parameters"]["properties"]
    assert "plan_ad" not in tools
    call = ModelCall.objects.get(purpose="check_page")
    assert (call.provider, call.outcome, call.input_tokens, call.output_tokens) == (
        "openai",
        "succeeded",
        1_200,
        300,
    )
    assert call.cost_usd == Decimal("0.0009")  # 1,200 x $0.25/M + 300 x $2.00/M.


def test_an_openai_reply_that_cant_be_used_is_handed_back_and_keeps_no_photo(
    openai_server: Callable[..., None], product_page_url: str, say: Callable[..., None]
) -> None:
    read_page = {"link": product_page_url, "target_seconds": None, "why": DEFAULT_WHY}
    openai_server(
        openai_turn("", ("call_1", "read_page", read_page)),
        openai_reply({"type": "refusal", "refusal": "I can't help with that."}),
        openai_turn("I couldn't check your page."),
    )

    say(f"Make an ad for {product_page_url}")

    assert read_page_result() == (
        "Failed: a model's answer couldn't be used (gpt-5-mini gave no usable answer for "
        "check_page)."
    )
    assert not Job.objects.get().product.photos.exists()


# --- When the tool itself fails -----------------------------------------------------------


def test_an_unexpected_error_is_handed_back_with_the_details_in_the_server_log(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    settings: Settings,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    api: APIClient,
    session_id: str,
) -> None:
    # Storage points at a file, not a folder, so saving the page's HTML blows up.
    (tmp_path / "not-a-folder").write_text("")
    settings.MEDIA_ROOT = tmp_path / "not-a-folder"
    reading(fake_model, product_page_url)

    with caplog.at_level(logging.ERROR, logger="agents.loop"):
        say(f"Make an ad for {product_page_url}")

    assert read_page_result() == (
        "Failed: an unexpected error stopped the tool. The details are in the server log."
    )
    [logged] = caplog.records
    checkpoint = ToolCall.objects.get(tool="read_page")
    assert logged.getMessage() == f"The read_page tool failed for checkpoint {checkpoint.pk}"
    assert logged.exc_info is not None
    # The tool is over, result and all: the producer isn't left waiting on it.
    assert checkpoint.finished
    # The warnings report names the tool and the error, as the server log does.
    [(level, text)] = [each for each in recorded(api, session_id) if "tool failed" in each[1]]
    assert level == "problem"
    assert text.startswith("The producer's read_page tool failed (")
    assert text.endswith("). The agent was told and carries on.")
