"""The shop's own gallery list for a product page, read from the shop itself (#1689)."""

import json
from typing import Any

import pytest

from adforge.retry import OutsideServiceDown
from jobs import page, shop_gallery
from jobs.page_source import SavedPageMissing


def shopify_record(
    monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception
) -> list[tuple[str, dict[str, Any]]]:
    """Answer every download with `answer`; gives the downloads asked for."""
    asked: list[tuple[str, dict[str, Any]]] = []

    def download(url: str, **options: Any) -> page.Download:
        asked.append((url, options))
        if isinstance(answer, Exception):
            raise answer
        return page.Download(url, answer, "application/json", "utf-8")

    monkeypatch.setattr(page, "download", download)
    return asked


def images(*links: str) -> bytes:
    return json.dumps({"title": "Box", "images": list(links)}).encode()


@pytest.mark.parametrize(
    "path",
    [
        "/products/wood-box",
        "/en/products/wood-box",
        "/en-us/products/wood-box?variant=7",
        "/collections/gifts/products/wood-box",
        "/fr-ca/collections/gifts/products/wood-box",
    ],
)
def test_a_shopify_page_gives_the_product_records_images_in_order(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    asked = shopify_record(
        monkeypatch, images("//shop.example/cdn/shop/files/a.jpg", "/cdn/shop/files/b.jpg")
    )

    found = shop_gallery.gallery(f"https://shop.example{path}", "<html></html>")

    assert found == [
        "https://shop.example/cdn/shop/files/a.jpg",
        "https://shop.example/cdn/shop/files/b.jpg",
    ]
    [(url, options)] = asked
    assert url == "https://shop.example/products/wood-box.js"
    assert options == {"max_bytes": 2_000_000, "what": "shop product record"}


def test_a_page_that_is_no_product_page_asks_for_no_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = shopify_record(monkeypatch, images("https://shop.example/a.jpg"))

    assert shop_gallery.gallery("https://shop.example/pages/about", "<html></html>") == []
    assert asked == []


def test_a_shopify_cdn_link_becomes_the_shops_own_link(monkeypatch: pytest.MonkeyPatch) -> None:
    shopify_record(
        monkeypatch,
        images(
            "https://cdn.shopify.com/s/files/1/0123/4567/files/lid.jpg?v=9",
            "https://cdn.shopify.com/s/files/1/0123/4567/products/box.png",
            "https://cdn.shopify.com/s/other/thing.jpg",
        ),
    )

    assert shop_gallery.gallery("https://shop.example/products/box", "") == [
        "https://shop.example/cdn/shop/files/lid.jpg?v=9",
        "https://shop.example/cdn/shop/products/box.png",
        "https://cdn.shopify.com/s/other/thing.jpg",
    ]


def test_repeats_are_dropped_and_at_most_24_photos_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    links = [f"https://shop.example/cdn/shop/files/{n}.jpg" for n in range(30)]
    shopify_record(monkeypatch, images(links[0], links[0], *links[1:]))

    assert shop_gallery.gallery("https://shop.example/products/box", "") == links[:24]


@pytest.mark.parametrize(
    "answer",
    [
        page.PageUnreadable("The page answered 404."),
        OutsideServiceDown("The shop is down."),
        SavedPageMissing("A page saved without its shop record."),
        b"<html>not json</html>",
        b'{"title": "Box"}',
        b'["a.jpg"]',
    ],
)
def test_a_record_that_cannot_be_read_gives_no_list_and_one_log_line(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    answer: bytes | Exception,
) -> None:
    shopify_record(monkeypatch, answer)

    with caplog.at_level("INFO", logger="jobs.shop_gallery"):
        assert shop_gallery.gallery("https://shop.example/products/box", "<html></html>") == []
    assert len(caplog.records) == 1


WIX_A = "a1b2c3_" + "0" * 32 + "~mv2.jpg"
WIX_B = "d4e5f6_" + "f" * 32 + "~mv2.PNG"


def wix_page(*lists: list[dict[str, Any]]) -> str:
    data = ", ".join(f'"media": {json.dumps(items)}' for items in lists)
    return (
        '<img src="https://static.wixstatic.com/media/x.jpg">'
        f'<script>window.data = {{{data}, "other": 1}};</script>'
    )


def test_a_wix_page_gives_its_photos_and_skips_videos_and_other_names() -> None:
    html = wix_page(
        [
            {"id": WIX_A, "mediaType": "PHOTO"},
            {"id": "a1b2c3_" + "1" * 32 + "~mv2.mp4", "mediaType": "VIDEO"},
            {"url": WIX_B},
            {"id": "logo.png", "mediaType": "IMAGE"},
        ]
    )

    assert shop_gallery.gallery("https://shop.example/product-page/toffee", html) == [
        f"https://static.wixstatic.com/media/{WIX_A}",
        f"https://static.wixstatic.com/media/{WIX_B}",
    ]


def test_a_wix_page_uses_the_first_media_list_that_gives_a_photo() -> None:
    html = wix_page([{"id": "logo.png"}], [{"id": WIX_B, "mediaType": "IMAGE"}])

    assert shop_gallery.gallery("https://shop.example/product-page/toffee", html) == [
        f"https://static.wixstatic.com/media/{WIX_B}"
    ]


def test_media_lists_are_read_only_on_a_wix_page() -> None:
    html = f'<script>{{"media": [{{"id": "{WIX_A}"}}]}}</script>'

    assert shop_gallery.gallery("https://shop.example/item", html) == []


def json_ld(*blocks: Any) -> str:
    texts = [block if isinstance(block, str) else json.dumps(block) for block in blocks]
    return "".join(f'<script type="application/ld+json">{text}</script>' for text in texts)


@pytest.mark.parametrize(
    ("image", "found"),
    [
        ("/img/a.jpg", ["https://shop.example/img/a.jpg"]),
        (
            ["//cdn.example/a.jpg", {"contentUrl": "b.jpg"}],
            ["https://cdn.example/a.jpg", "https://shop.example/item/b.jpg"],
        ),
        ({"contentURL": "https://cdn.example/c.jpg"}, ["https://cdn.example/c.jpg"]),
        (
            {"@type": "ImageObject", "url": "https://cdn.example/d.jpg"},
            ["https://cdn.example/d.jpg"],
        ),
    ],
)
def test_the_schema_org_product_gives_its_image_in_every_shape(
    image: Any, found: list[str]
) -> None:
    html = json_ld({"@context": "https://schema.org", "@type": "Product", "image": image})

    assert shop_gallery.gallery("https://shop.example/item/", html) == found


def test_the_product_is_found_inside_a_graph_a_main_entity_and_a_product_group() -> None:
    html = json_ld(
        "{ not json",
        {"@type": "Organization", "image": "https://shop.example/logo.png"},
        {"@graph": [{"@type": ["Product", "Thing"], "image": []}]},
        {"@type": "WebPage", "mainEntity": {"@type": "ProductGroup", "image": ["/g.jpg"]}},
    )

    assert shop_gallery.gallery("https://shop.example/item", html) == ["https://shop.example/g.jpg"]


def test_a_page_with_no_list_gives_an_empty_one() -> None:
    assert shop_gallery.gallery("https://shop.example/item", "<html><img src=a.jpg></html>") == []
