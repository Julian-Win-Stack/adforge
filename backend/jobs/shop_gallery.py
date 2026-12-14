"""The shop's own gallery list for a product page (prototype, Dec 14): every photo the shop
lists for the product, read from the shop itself, so the photo library keeps all of them
whether or not the page drew them in its screenshot.

Where a shop gives its list:
- Shopify: /products/<handle>.js, the product's own record, every image in gallery order.
- Wix: the product's "media" list in the page's own data.
- Other shops: the page's schema.org Product "image" list (JSON-LD), as Etsy, WooCommerce,
  BigCommerce and Squarespace give it.
An empty list means the shop gave none, and Firecrawl's product record stands in."""

import json
import logging
import re
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

from adforge.retry import OutsideServiceDown

from . import page

logger = logging.getLogger(__name__)

# The most photos taken from one list, as the picker is shown at most this many.
MOST_PHOTOS = 24
MOST_RECORD_BYTES = 2_000_000
SHOPIFY_PRODUCT = re.compile(
    r"^(?:/[a-z]{2}(?:-[a-z]{2})?)?(?:/collections/[^/]+)?/products/([^/?#]+)"
)
WIX_MEDIA = re.compile(r'"media"\s*:\s*\[')
WIX_FILE = re.compile(r"^[0-9a-f]{6}_[0-9a-f]{32}~mv2\.(?:jpe?g|png|webp|gif)$", re.I)
JSON_LD = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I
)


def gallery(page_url: str, html: str) -> list[str]:
    """The shop's own list of the product's photos at `page_url`, from the shop itself, in
    its gallery order; empty when the shop gives none."""
    for found in (_shopify(page_url), _wix(html), _json_ld(html, page_url)):
        if found:
            return list(dict.fromkeys(found))[:MOST_PHOTOS]
    return []


def _shopify(page_url: str) -> list[str]:
    parts = urlparse(page_url)
    match = SHOPIFY_PRODUCT.match(parts.path)
    if not match:
        return []
    record_url = urlunparse(parts._replace(path=f"/products/{match.group(1)}.js", query=""))
    try:
        got = page.download(record_url, max_bytes=MOST_RECORD_BYTES, what="shop product record")
        record = json.loads(got.content)
    except (page.PageUnreadable, OutsideServiceDown, ValueError) as error:
        logger.info("No Shopify record at %s: %s", record_url, error)
        return []
    images = record.get("images") if isinstance(record, dict) else None
    if not isinstance(images, list):
        return []
    host = parts.netloc
    return [
        _on_shop_host(_absolute(str(image), page_url), host)
        for image in images
        if isinstance(image, str)
    ]


SHOPIFY_CDN = re.compile(r"^https?://cdn\.shopify\.com/s/files/(?:\d+/)+(files|products)/(.+)$")


def _on_shop_host(url: str, host: str) -> str:
    """A Shopify CDN link as the shop's own pages give it (/cdn/shop/...), the same file, so
    it is the same link as the page's copy of the photo."""
    match = SHOPIFY_CDN.match(url)
    return f"https://{host}/cdn/shop/{match.group(1)}/{match.group(2)}" if match else url


def _wix(html: str) -> list[str]:
    if "wixstatic.com" not in html:
        return []
    decoder = json.JSONDecoder()
    for match in WIX_MEDIA.finditer(html):
        try:
            items, _ = decoder.raw_decode(html, match.end() - 1)
        except ValueError:
            continue
        files = [
            str(item.get("id") or item.get("url") or "")
            for item in items
            if isinstance(item, dict)
            and str(item.get("mediaType") or "PHOTO").upper() in ("PHOTO", "IMAGE")
        ]
        photos = [name for name in files if WIX_FILE.match(name)]
        if photos:
            return [f"https://static.wixstatic.com/media/{name}" for name in photos]
    return []


def _json_ld(html: str, page_url: str) -> list[str]:
    for block in JSON_LD.findall(html):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for product in _products(data):
            images = [_absolute(url, page_url) for url in _image_urls(product.get("image"))]
            if images:
                return images
    return []


def _products(data: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            found.extend(_products(item))
    elif isinstance(data, dict):
        kind = data.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "Product" in kinds or "ProductGroup" in kinds:
            found.append(data)
        for key in ("@graph", "mainEntity"):
            if key in data:
                found.extend(_products(data[key]))
    return found


def _image_urls(image: Any) -> list[str]:
    if isinstance(image, str):
        return [image]
    if isinstance(image, list):
        return [url for item in image for url in _image_urls(item)]
    if isinstance(image, dict):
        url = image.get("contentURL") or image.get("contentUrl") or image.get("url")
        return [str(url)] if url else []
    return []


def _absolute(url: str, page_url: str) -> str:
    if url.startswith("//"):
        return "https:" + url
    return urljoin(page_url, url)
