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
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs.product_page_finder import FoundProduct, find_product_page

from .conftest import openai_answer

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
    fake_model.respond(PURPOSE, *[OutsideServiceDown("busy")] * 3)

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
