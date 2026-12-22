"""Finding a shop's product page (ADR 0054): the web search's answer is faked, the shop is a
real local web server."""

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

from adforge.retry import OutsideServiceDown
from gateway import catalog
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs.product_page_finder import FoundProduct, _same_site, find_product_page

from .conftest import openai_answer, openai_reply

pytestmark = pytest.mark.django_db

PURPOSE = "find_product_page"


def _product_page(name: str) -> str:
    declared = {"@type": "Product", "name": name, "image": [f"/cdn/{name}.jpg"]}
    return (
        f'<title>{name} | Kiln</title><script type="application/ld+json">'
        f"{json.dumps(declared)}</script><h1>{name}</h1>"
    )


@pytest.fixture
def shop(httpserver: HTTPServer) -> str:
    """A shop with one product page. Anything else it is asked for answers 404."""
    httpserver.expect_request("/products/blue-mug").respond_with_data(
        _product_page("Mug"), content_type="text/html"
    )
    httpserver.expect_request("/").respond_with_data(
        '<meta property="og:type" content="website"><title>Kiln</title>', content_type="text/html"
    )
    return httpserver.url_for("").rstrip("/")


def _sells(httpserver: HTTPServer, listed: dict[str, str], best_sellers: list[str]) -> None:
    """Have the shop give its own list: each product's handle and title, and the best
    sellers' handles in order."""
    links = "".join(
        f'<img src="/cdn/products/{handle}.jpg"><a href="/collections/all/products/{handle}">'
        for handle in best_sellers
    )
    httpserver.expect_request(
        "/collections/all", query_string={"sort_by": "best-selling"}
    ).respond_with_data(links, content_type="text/html")
    products = [{"handle": handle, "title": title} for handle, title in listed.items()]
    httpserver.expect_request("/products.json").respond_with_json({"products": products})
    for handle, title in listed.items():
        httpserver.expect_request(f"/products/{handle}").respond_with_data(
            _product_page(title), content_type="text/html"
        )


def _found(shop: str, product: str = "Mug") -> FoundProduct | None:
    return find_product_page(website=shop, shop_name="Kiln", product=product)


def _blue_mug(shop: str) -> FoundProduct:
    return FoundProduct(link=f"{shop}/products/blue-mug", name="Mug", photo=f"{shop}/cdn/Mug.jpg")


def test_the_page_the_web_search_finds_is_opened_for_its_name_and_photo(
    fake_model: FakeModel, shop: str
) -> None:
    # The shop gives no list: the search's answer is enough.
    fake_model.respond(PURPOSE, {"link": f"{shop}/products/blue-mug?utm_source=openai"})

    assert _found(shop) == _blue_mug(shop)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param("{shop}/products/gone", id="a dead link"),
        pytest.param("{shop}/", id="a page that is no product's"),
        pytest.param("NONE", id="NONE"),
        pytest.param("I could not find it", id="not a link"),
        pytest.param("http://[broken/products/mug", id="a broken link"),
    ],
)
def test_the_shops_own_list_is_the_backup(
    fake_model: FakeModel, httpserver: HTTPServer, shop: str, answer: str
) -> None:
    _sells(httpserver, {"plate": "Plate", "mug-350": "Mug 350 ml - Sage"}, ["plate", "mug-350"])
    fake_model.respond(PURPOSE, {"link": answer.format(shop=shop)})

    found = _found(shop)

    assert found is not None
    assert (found.link, found.name) == (f"{shop}/products/mug-350", "Mug 350 ml - Sage")


def test_a_failed_search_still_searches_the_shops_list(
    fake_model: FakeModel, httpserver: HTTPServer, shop: str
) -> None:
    _sells(httpserver, {"mug": "Mug"}, ["mug"])
    fake_model.respond(PURPOSE, OutsideServiceDown("busy"))

    found = _found(shop)

    assert found is not None and found.link == f"{shop}/products/mug"


def test_a_page_on_another_domain_is_refused(
    fake_model: FakeModel, httpserver: HTTPServer, shop: str
) -> None:
    elsewhere = shop.replace("localhost", "127.0.0.1")
    fake_model.respond(PURPOSE, {"link": f"{elsewhere}/products/blue-mug"})
    assert _found(shop) is None

    # Nor through a link on the shop that leads there.
    httpserver.expect_request("/go").respond_with_response(
        Response(status=302, headers={"Location": f"{elsewhere}/products/blue-mug"})
    )
    fake_model.respond(PURPOSE, {"link": f"{shop}/go"})
    assert _found(shop) is None


def test_several_products_of_the_name_take_the_best_seller(
    fake_model: FakeModel, httpserver: HTTPServer, shop: str
) -> None:
    _sells(
        httpserver,
        {"mug-red": "Mug - Red", "mug-tall": "Tall Mug", "mug-sage": "Mug - Sage"},
        ["mug-tall", "mug-sage", "mug-red"],
    )
    fake_model.respond(PURPOSE, {"link": "NONE"})

    found = _found(shop)

    assert found is not None and found.link == f"{shop}/products/mug-sage"


@pytest.mark.parametrize(
    ("titles", "link"),
    [
        pytest.param({"a": "Tall Stoneware Mug", "b": "Plate"}, "/products/a", id="one"),
        pytest.param({"a": "Tall Stoneware Mug", "b": "Wide Stoneware Mug"}, None, id="two"),
    ],
)
def test_a_looser_name_counts_only_when_one_product_has_it(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    shop: str,
    titles: dict[str, str],
    link: str | None,
) -> None:
    _sells(httpserver, titles, [])
    fake_model.respond(PURPOSE, {"link": "NONE"})

    found = _found(shop, "Mug Stoneware")

    assert (found and found.link) == (link and f"{shop}{link}")


def test_a_best_seller_the_list_leaves_out_is_looked_up(
    fake_model: FakeModel, httpserver: HTTPServer, shop: str
) -> None:
    _sells(httpserver, {"plate": "Plate"}, ["blue-mug", "plate"])
    httpserver.expect_request("/products/blue-mug.js").respond_with_json({"title": "Mug - Blue"})
    fake_model.respond(PURPOSE, {"link": "NONE"})

    assert _found(shop) == _blue_mug(shop)


@pytest.mark.parametrize("website", ["", "not a website", "http://[broken"])
def test_a_website_that_is_none_finds_nothing(fake_model: FakeModel, website: str) -> None:
    # The fake has nothing scripted, so asking it would raise.
    assert _found(website) is None


def test_the_search_is_offered_and_its_searches_are_paid_for(
    httpserver: HTTPServer, openai_server: Callable[..., None], shop: str
) -> None:
    reply = openai_answer({"link": f"{shop}/products/blue-mug"})
    reply["tool_usage"] = {"web_search": {"num_requests": 2}}
    openai_server(reply)

    assert _found(shop) == _blue_mug(shop)

    [asked] = _asked(httpserver)
    assert asked["tools"] == [{"type": "web_search"}]
    call = ModelCall.objects.get()
    assert (call.purpose, call.outcome) == (PURPOSE, "succeeded")
    # gpt-5.6-terra: 1,200 x $2/M in + 300 x $12/M out = $0.006, and 2 searches at $0.01.
    assert call.cost_usd == Decimal("0.026")


def test_an_unusable_answers_searches_are_paid_for_too(
    openai_server: Callable[..., None], shop: str
) -> None:
    reply: dict[str, Any] = openai_answer({"wrong": "shape"})
    # Without the API's own count, its search steps are counted; opening a page is no search.
    reply["output"] = [
        {"type": "web_search_call", "id": "ws_1", "status": "completed", "action": action}
        for action in ({"type": "search", "query": "mug"}, {"type": "open_page", "url": shop})
    ] + reply["output"]
    openai_server(reply)

    assert _found(shop) is None

    call = ModelCall.objects.get()
    assert (call.outcome, call.cost_usd) == ("failed", Decimal("0.016"))


def _asked(httpserver: HTTPServer) -> list[dict[str, Any]]:
    requests: list[Request] = [request for request, _ in httpserver.log]
    return [request.get_json() for request in requests if request.path == "/v1/responses"]


@pytest.mark.parametrize("path", ["/", "/journal/mugs"])
def test_a_page_that_only_features_a_product_is_not_its_page(
    fake_model: FakeModel, httpserver: HTTPServer, path: str
) -> None:
    shop = httpserver.url_for("").rstrip("/")
    kind = "website" if path == "/" else "article"
    httpserver.expect_request("/products/gone").respond_with_response(
        Response(status=302, headers={"Location": path})
    )
    httpserver.expect_request(path).respond_with_data(
        f'<meta property="og:type" content="{kind}">{_product_page("Featured")}',
        content_type="text/html",
    )
    fake_model.respond(PURPOSE, {"link": f"{shop}/products/gone"})

    assert _found(shop) is None


@pytest.mark.parametrize(
    ("answered", "declared"),
    [
        pytest.param("/products/mug?srsltid=1", "/products/mug", id="a tracking mark"),
        pytest.param("/products/mug", "/products/mug?variant=1", id="a declared variant"),
    ],
)
def test_a_declared_address_that_differs_only_by_its_query_is_the_pages_own(
    fake_model: FakeModel, httpserver: HTTPServer, answered: str, declared: str
) -> None:
    shop = httpserver.url_for("").rstrip("/")
    mug = {"@type": "Product", "name": "Mug", "url": declared}
    httpserver.expect_request("/products/mug").respond_with_data(
        f'<script type="application/ld+json">{json.dumps(mug)}</script>', content_type="text/html"
    )
    fake_model.respond(PURPOSE, {"link": f"{shop}{answered}"})

    assert _found(shop) == FoundProduct(link=f"{shop}/products/mug", name="Mug", photo="")


def test_a_page_that_only_says_its_type_is_a_product_gives_its_own_title(
    fake_model: FakeModel, httpserver: HTTPServer
) -> None:
    shop = httpserver.url_for("").rstrip("/")
    httpserver.expect_request("/mug").respond_with_data(
        '<title>Mug | Kiln</title><meta property="og:type" content="product">'
        '<meta property="og:title" content="Mug"><meta property="og:image" content="/mug.jpg">',
        content_type="text/html",
    )
    fake_model.respond(PURPOSE, {"link": f"{shop}/mug"})

    assert _found(shop) == FoundProduct(link=f"{shop}/mug", name="Mug", photo=f"{shop}/mug.jpg")


@pytest.mark.parametrize(
    ("link", "shop", "same"),
    [
        ("https://www.kiln.example/a", "https://kiln.example", True),
        ("https://kiln.example/a", "https://www.kiln.example", True),
        ("https://kiln.example.org/a", "https://kiln.example", False),
        ("https://notkiln.example/a", "https://kiln.example", False),
    ],
)
def test_www_is_the_same_shop(link: str, shop: str, same: bool) -> None:
    assert _same_site(link, shop) is same


def test_a_sample_does_not_win_over_the_product_unless_asked_for(
    fake_model: FakeModel, httpserver: HTTPServer, shop: str
) -> None:
    _sells(httpserver, {"sample": "Mug - Sample", "mug": "Mug"}, ["sample", "mug"])
    fake_model.respond(PURPOSE, {"link": "NONE"}, {"link": "NONE"})

    found, sample = _found(shop), _found(shop, "Mug Sample")

    assert found is not None and found.link == f"{shop}/products/mug"
    assert sample is not None and sample.link == f"{shop}/products/sample"


def test_a_shop_that_turns_us_away_is_not_waited_on_for_long(
    fake_model: FakeModel, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    monkeypatch.setattr("adforge.retry._sleep", waits.append)
    httpserver.expect_request("/products.json").respond_with_data(
        "", status=429, headers={"Retry-After": "300"}
    )
    fake_model.respond(PURPOSE, {"link": "NONE"})

    assert _found(httpserver.url_for("").rstrip("/")) is None

    assert waits == [5.0]


def test_an_answer_that_is_not_json_falls_through_to_the_list(
    httpserver: HTTPServer, openai_server: Callable[..., None], shop: str
) -> None:
    httpserver.expect_request("/v1/responses").respond_with_data("<html>", status=200)
    _sells(httpserver, {"mug": "Mug"}, ["mug"])

    found = _found(shop)

    assert found is not None and found.link == f"{shop}/products/mug"


def test_a_safety_filtered_answers_searches_are_paid_for_too(
    openai_server: Callable[..., None], shop: str
) -> None:
    reply = openai_reply({"type": "output_text", "text": "", "annotations": []}, "incomplete")
    reply["incomplete_details"] = {"reason": "content_filter"}
    reply["tool_usage"] = {"web_search": {"num_requests": 1}}
    openai_server(reply)

    assert _found(shop) is None

    assert ModelCall.objects.get().cost_usd == Decimal("0.016")


def test_only_the_product_page_search_may_search_the_web() -> None:
    assert frozenset({PURPOSE}) == catalog.WEB_SEARCH_PURPOSES
