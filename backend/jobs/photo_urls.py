"""The URL identity of a product photo, usable before Django is set up."""

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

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
    BigCommerce's stencil size; WordPress's -<w>x<h> copy; Etsy's `il_<w>x<h>.` size, which
    `il_fullxfull.` serves at the uploaded size. Other shops' links are left as they are. A
    bigger link that can't be fetched falls back to the link as the page gave it
    (jobs.work._photo_at)."""
    parts = urlparse(url)
    if "etsystatic.com" in parts.netloc and ETSY_SIZE.search(parts.path):
        # A cropped copy's link (/c/<x>/<y>/<w>/<h>/il/...) names the crop; /r/il/ the photo.
        path = re.sub(r"/c/(?:\d+/){4}il/", "/r/il/", parts.path)
        return urlunparse(parts._replace(path=ETSY_SIZE.sub("/il_fullxfull.", path)))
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
    if "/wp-content/uploads/" in parts.path and WORDPRESS_SIZE.search(parts.path):
        # WordPress (WooCommerce) keeps the upload and adds -<w>x<h> copies of it.
        return urlunparse(parts._replace(path=WORDPRESS_SIZE.sub("", parts.path)))
    return url


# Etsy's listing photo sizes: /il_794xN.<id>_<code>.jpg, /il_340x270.<id>_<code>.jpg ...
ETSY_SIZE = re.compile(r"/il_(?:\d+|full)x(?:\d+|N|full)\.", re.IGNORECASE)
BIGCOMMERCE_SIZE = re.compile(r"/images/stencil/(?:\d+x\d+|\d+w)/")
WORDPRESS_SIZE = re.compile(r"-\d+x\d+(?=\.(?:jpe?g|png|webp|gif)$)", re.IGNORECASE)


def same_key(url: str) -> str:
    """What one photo's links have in common at every size: host and path, with Shopify's
    `_<w>x<h>` size part taken off."""
    parts = urlparse(full_size(url))
    return parts.netloc + re.sub(r"_\d+x\d*(?=\.)", "", parts.path)


# Links that are always a buyer's photo from a review, never the shop's own: Etsy's review
# photos (/iap/), and the photo hosts of review apps and widgets.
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
    "air-reviews",
    "ali-reviews",
    "rivyo",
)


def from_reviews(url: str) -> bool:
    """Whether `url` is known to be a buyer's photo from a review section: an Etsy review
    photo, or one served by a review app. Such a photo is never the shop's own."""
    parts = urlparse(url)
    host, path = parts.netloc.casefold(), parts.path.casefold()
    if "etsystatic.com" in host and (path.startswith("/iap/") or "/iap_" in path):
        return True
    return any(name in host or f"/{name}/" in path for name in REVIEW_PHOTO_HOSTS)
