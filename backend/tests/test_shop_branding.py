"""The shared shop branding comes through the product-page read with providers faked."""

import io
import json
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone
from PIL import Image
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient
from werkzeug.wrappers import Response

from adforge import file_store
from agents.page_for_producer import page_view
from gateway.fake import FakeModel
from jobs.library import library_of
from jobs.models import Job, Product
from jobs.tasks import keep_page_branding, recover_page_branding

from .conftest import (
    PRODUCT_PAGE,
    READABLE,
    FakeFirecrawl,
    ScriptedProducer,
    chat,
    given_to_the_producer,
    picture,
    producer_turns,
    shampoo_picked,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_the_product_page_keeps_the_shops_logo_and_colours_apart_from_its_photos(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    httpserver: HTTPServer,
) -> None:
    page = firecrawl.page_read["data"]
    page["rawHtml"] = page["rawHtml"].replace(
        "</body>",
        '<header><picture><source srcset="/cdn/shop/files/shop-mark_120x.png?v=42 120w, '
        '/cdn/shop/files/shop-mark_600x.png?v=42 600w"><img data-src="/shop-logo.png" '
        'alt="Shop logo"></picture></header></body>',
    )
    current_src = f"{firecrawl.shop}/cdn/shop/files/shop-mark_600x.png?v=42&width=600"
    returned = firecrawl.marked["data"]["actions"]["javascriptReturns"][3]
    marks = json.loads(returned["value"])
    marks["imgs"].append({"n": 102, "src": current_src, "alt": "Shop logo", "w": 301, "h": 111})
    returned["value"] = json.dumps(marks)
    logo = Image.new("RGB", (80, 40), "#21529e")
    logo.paste("#f4a261", (60, 0, 80, 40))
    png = io.BytesIO()
    logo.save(png, "PNG")
    httpserver.expect_request("/shop-logo.png").respond_with_data(
        png.getvalue(), content_type="image/png"
    )
    httpserver.expect_request("/cdn/shop/files/shop-mark.png").respond_with_data(
        picture(320, 400, (33, 82, 158)), content_type="image/png"
    )
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", shampoo_picked({"gallery_images": [8, 102]}))

    producer.told(
        f"Make an ad for {shampoo_page_url}",
        ("read_page", {"link": shampoo_page_url, "target_seconds": None}),
        "I read the page.",
    )

    job = Job.objects.get()
    product = job.product
    assert file_store.whole_picture(file_store.read(product.shop_logo))
    assert product.brand_colours == ["#21529e", "#f4a261"]
    assert product.shop_logo not in [item.file for item in library_of(job)]
    assert job.product.photos.count() == 1
    assert all("shop-mark" not in photo.source_url for photo in job.product.photos.all())
    (read,) = [
        answer
        for answer in given_to_the_producer(producer_turns())
        if answer.get("tool") == "read_page"
    ]
    assert "Shop logo:" in read["result"]
    assert "Brand colours:\n#21529e, #f4a261" in read["result"]
    assert {"label": "Shop logo", "key": product.shop_logo} in read["pictures"]
    assert job.session is not None
    another_ad = Job.start(job.session)
    words, pictures = page_view(another_ad)
    assert "#21529e, #f4a261" in words
    assert [
        (picture.label, picture.key) for picture in pictures if picture.label == "Shop logo"
    ] == [("Shop logo", product.shop_logo)]
    assert len(firecrawl.requests) == 3


def test_a_page_without_a_shop_logo_says_so_to_the_producer_and_developer_only(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
) -> None:
    _read_page(producer, fake_model, product_page_url)

    job = Job.objects.get()
    words, pictures = page_view(job)
    assert "shop logo:\nnot on the page" in words.casefold()
    assert "brand colours:\nnot on the page" in words.casefold()
    assert not job.product.shop_logo
    assert job.product.brand_colours == []
    assert not any(picture.label == "Shop logo" for picture in pictures)
    assert [warning["kind"] for warning in job.product.warnings].count("shop_logo_missing") == 1
    assert all("shop logo" not in text for _, text in chat(api, producer.session_id))


def test_logo_download_failure_leaves_the_page_and_its_declared_colours_usable(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
) -> None:
    url = _shop_page(
        httpserver,
        head='<meta name="theme-color" content="#abc123">'
        "<style>.shop header {background: #145b62} .other header {background: #abc123} "
        ".shop button.cta {background: #123456; background-color: rgb(245, 128, 35)}</style>",
        header='<div class="shop"><header><img class="logo" src="/missing-logo.png"></header>'
        '<button class="cta">Add to cart</button></div>',
    )
    httpserver.expect_request("/missing-logo.png").respond_with_data("Gone", status=404)
    _read_page(producer, fake_model, url)

    job = Job.objects.get()
    assert job.status == Job.Status.PAGE_READ
    assert not job.product.shop_logo
    assert job.product.brand_colours == ["#145b62", "#f58023"]
    assert any(warning["kind"] == "page_branding_failed" for warning in job.product.warnings)


def test_the_declared_shop_svg_is_kept_as_a_picture(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
) -> None:
    url = _shop_page(
        httpserver,
        head='<script type="application/ld+json">{"@graph":[{"@type":"Organization",'
        '"logo":{"@type":"ImageObject","url":"/brand.svg"}}]}</script>',
    )
    httpserver.expect_request("/brand.svg").respond_with_data(
        '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40">'
        '<rect width="65" height="40" fill="#286928"/>'
        '<rect x="65" width="15" height="40" fill="#af3144"/>'
        f'<image href="{httpserver.url_for("/outside-image.png")}" width="20" height="20"/></svg>',
        content_type="image/svg+xml",
    )
    _read_page(producer, fake_model, url)

    product = Product.objects.get()
    with Image.open(io.BytesIO(file_store.read(product.shop_logo))) as logo:
        assert logo.format == "PNG"
        assert logo.size == (80, 40)
    assert product.brand_colours == ["#286928", "#af3144"]
    assert all(request.path != "/outside-image.png" for request, _ in httpserver.log)


def test_page_read_returns_before_branding_and_old_work_cant_overwrite_the_current_page(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatched: list[tuple[str, str, str | None, str]] = []

    def hold(*, args: tuple[str, str, str | None, str], **_: Any) -> None:
        dispatched.append(args)

    monkeypatch.setattr(keep_page_branding, "apply_async", hold)
    url = _shop_page(httpserver, header='<header><img alt="Logo" src="/late-logo.png"></header>')
    _read_page(producer, fake_model, url)

    job = Job.objects.get()
    assert job.status == Job.Status.PAGE_READ
    assert job.product.page_branding_queued_at is not None
    (work,) = dispatched
    assert work[:2] == (str(job.pk), job.product.page_html_key)
    assert all(request.path != "/late-logo.png" for request, _ in httpserver.log)

    def replace_page(_: Any) -> Response:
        try:
            Product.objects.filter(pk=job.product_id).update(
                page_html_key="replacement.html",
                shop_logo="replacement.png",
                brand_colours=["#0162d4"],
            )
        finally:
            connection.close()
        return Response(picture(80, 40, (10, 20, 30)), content_type="image/png")

    httpserver.expect_request("/late-logo.png").respond_with_handler(replace_page)
    keep_page_branding(*work)

    job.product.refresh_from_db()
    assert job.product.shop_logo == "replacement.png"
    assert job.product.brand_colours == ["#0162d4"]
    assert job.product.page_branding_queued_at is not None
    assert [request.path for request, _ in httpserver.log].count("/late-logo.png") == 1


def test_lost_branding_dispatch_is_recovered_once_and_uses_the_accepted_page(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatched: list[tuple[str, str, str | None, str]] = []

    def hold(*, args: tuple[str, str, str | None, str], **_: Any) -> None:
        dispatched.append(args)

    monkeypatch.setattr(keep_page_branding, "apply_async", hold)
    url = _shop_page(
        httpserver, header='<header><img src="/shop-logo.png" alt="Shop logo"></header>'
    )
    httpserver.expect_request("/shop-logo.png").respond_with_data(
        picture(80, 40, (16, 32, 48)), content_type="image/png"
    )
    _read_page(producer, fake_model, url)
    job = Job.objects.get()
    Product.objects.filter(pk=job.product_id).update(
        page_branding_queued_at=timezone.now() - timedelta(minutes=11)
    )
    recover_page_branding()
    recover_page_branding()
    original, retried = dispatched
    assert original[:2] == retried[:2] == (str(job.pk), job.product.page_html_key)
    assert original[-1] != retried[-1]
    keep_page_branding(*original)
    assert all(request.path != "/shop-logo.png" for request, _ in httpserver.log)
    keep_page_branding(*retried)
    job.product.refresh_from_db()
    assert job.product.page_branding_queued_at is None
    assert file_store.exists(job.product.shop_logo)
    assert [row["kind"] for row in job.product.warnings].count("page_branding_recovered") == 1


def _read_page(producer: ScriptedProducer, fake_model: FakeModel, url: str) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {url}",
        ("read_page", {"link": url, "target_seconds": None}),
        "I read the page.",
    )


def _shop_page(httpserver: HTTPServer, *, head: str = "", header: str = "") -> str:
    page = PRODUCT_PAGE.format(side=httpserver.url_for("/cdn/mug-side.png"))
    page = page.replace("</head>", f"{head}</head>").replace("<body>", f"<body>{header}")
    httpserver.expect_request("/shop-page").respond_with_data(page, content_type="text/html")
    return httpserver.url_for("/shop-page")
