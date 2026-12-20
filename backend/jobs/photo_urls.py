"""The URL identity of a product photo, usable before Django is set up."""

import re
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlparse, urlunparse

# The size Shopify's image server was asked for in a file name, just before its type:
# `_<w>x<h>`, `_x<h>` or one of its old size names, with any crop and pixel density (`@2x`)
# after it.
SHOPIFY_SIZE = re.compile(
    r"_(?:\d+x\d*|x\d+|pico|icon|thumb|small|compact|medium|large|grande|original|master)"
    r"(?:_crop_[a-z]+)?(?:@\dx)?(?=\.)",
    re.I,
)


def full_size(url: str) -> str:
    """`url` with the size asked of the shop's image server taken off: Shopify's width,
    height and crop, and its `_<w>x<h>` size in the file name; Amazon's `._..._.` part.
    BigCommerce's stencil size; WordPress's -<w>x<h> copy; and Etsy's sized or cropped
    copies. Other shops' links are left as they are."""
    etsy = etsy_original(url)
    if etsy != url:
        return etsy
    parts = urlparse(url)
    if "/cdn/shop/" in parts.path or "cdn.shopify.com" in parts.netloc:
        kept = [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key not in ("width", "height", "crop")
        ]
        path = SHOPIFY_SIZE.sub("", parts.path)
        return urlunparse(parts._replace(path=path, query=urlencode(kept)))
    if "media-amazon.com" in parts.netloc:
        return urlunparse(parts._replace(path=re.sub(r"\._[^/]*_\.", ".", parts.path), query=""))
    if BIGCOMMERCE_SIZE.search(parts.path):
        # BigCommerce's stencil server: /images/stencil/<w>x<h>/... serves any size, and
        # "original" the uploaded photo.
        return urlunparse(
            parts._replace(path=BIGCOMMERCE_SIZE.sub("/images/stencil/original/", parts.path))
        )
    if _host_is((parts.hostname or "").rstrip("."), "wixstatic.com") and "/v1/" in parts.path:
        # Wix's image server: /media/<file>/v1/<fill or fit>/<size>/<name> is a sized copy and
        # /media/<file> alone the uploaded photo (a 3000 px photo was read at 488 px).
        return urlunparse(parts._replace(path=parts.path.split("/v1/")[0], query=""))
    if "/wp-content/uploads/" in parts.path and WORDPRESS_SIZE.search(parts.path):
        # WordPress (WooCommerce) keeps the upload and adds -<w>x<h> copies of it.
        return urlunparse(parts._replace(path=WORDPRESS_SIZE.sub("", parts.path)))
    return url


ETSY_SIZE = re.compile(r"/il_(?:\d+|full)x(?:\d+|N|full)\.", re.IGNORECASE)
ETSY_CROP = re.compile(r"/c/(?:\d+/){4}il/")
BIGCOMMERCE_SIZE = re.compile(r"/images/stencil/(?:\d+x\d+|\d+w)/")
WORDPRESS_SIZE = re.compile(r"-\d+x\d+(?=\.(?:jpe?g|png|webp|gif)$)", re.IGNORECASE)


def _host_is(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def etsy_original(url: str) -> str:
    """Use Etsy's uncropped original when the link is for a listing photo."""
    parts = urlparse(url)
    if not _host_is((parts.hostname or "").rstrip("."), "etsystatic.com"):
        return url
    if not ETSY_SIZE.search(parts.path):
        return url
    path = ETSY_SIZE.sub("/il_fullxfull.", ETSY_CROP.sub("/r/il/", parts.path))
    return urlunparse(parts._replace(path=path))


def same_key(url: str) -> str:
    """What one photo's links have in common at every size: host and path, with Shopify's
    `_<w>x<h>` size part taken off."""
    parts = urlparse(full_size(url))
    return parts.netloc + re.sub(r"_\d+x\d*(?=\.)", "", parts.path)


REVIEW_PHOTO_HOSTS = (
    "vitals.app",
    "judge.me",
    "judgeme.imgix.net",
    "loox.io",
    "loox.app",
    "stamped.io",
    "okendo.io",
    "yotpo.com",
    "reviews.io",
    "trustpilot.com",
    "junip.co",
    "opinew.com",
    "airreviews.io",
    "air-reviews.com",
    "ali-reviews.com",
    "rivyo.com",
)


def from_reviews(url: str) -> bool:
    """Whether the URL identifies an Etsy review photo or a review app's image host."""
    parts = urlparse(url)
    host = (parts.hostname or "").rstrip(".")
    if _host_is(host, "etsystatic.com"):
        return parts.path.casefold().startswith("/iap/")
    return any(_host_is(host, domain) for domain in REVIEW_PHOTO_HOSTS)


def customer_full_size(url: str) -> str:
    """Ask review image hosts for the original, retaining their other query fields."""
    if not from_reviews(url):
        return full_size(url)
    parts = urlparse(full_size(url))
    size_keys = {"width", "height", "quality", "crop"}
    query = "&".join(
        part
        for part in parts.query.split("&")
        if unquote_plus(part.partition("=")[0]).casefold() not in size_keys
    )
    return urlunparse(parts._replace(query=query))
