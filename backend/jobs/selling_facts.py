"""Read the shop's structured selling facts from the data already fetched for page reading."""

import json
import math
from collections.abc import Iterable, Iterator
from datetime import date
from typing import Any, TypedDict
from urllib.parse import urljoin

from .page import DECLARED_DATA_HEADING, ProductPage

NOT_ON_PAGE = "not on the page"
AVAILABILITY = {
    "InStock": "in stock",
    "OutOfStock": "out of stock",
    "SoldOut": "sold out",
    "BackOrder": "on back order",
    "Discontinued": "discontinued",
    "InStoreOnly": "in store only",
    "LimitedAvailability": "limited availability",
    "OnlineOnly": "online only",
    "PreOrder": "preorder",
    "PreSale": "presale",
}


class SellingFacts(TypedDict, total=False):
    stock: list[str]
    rating: str
    sale_ends: list[str]


def read(record: dict[str, Any] | None, page: ProductPage, page_url: str) -> SellingFacts:
    """Facts from the shop's record and the declared data of this product, if unambiguous."""
    product = _declared_product(page, page_url)
    declared = list(_offers(product))
    declared_stock = [
        (name, sku, status)
        for offer, name, sku in declared
        if (status := _availability(offer.get("availability")))
    ]
    record_stock = _record_stock(record, declared_stock)
    stock = record_stock or [
        _label(name or (sku if len(declared) > 1 else ""), status)
        for name, sku, status in declared_stock
    ]
    sale = [
        _label(name or (sku if len(declared) > 1 else ""), ends)
        for offer, name, sku in declared
        if (ends := _date(offer.get("priceValidUntil")))
    ]
    return {
        "stock": list(dict.fromkeys(stock)),
        "rating": _rating(product.get("aggregateRating")),
        "sale_ends": list(dict.fromkeys(sale)),
    }


def _declared_product(page: ProductPage, page_url: str) -> dict[str, Any]:
    listed = page.declared.removeprefix(DECLARED_DATA_HEADING)
    products = [
        product
        for line in listed.split("\n")
        if line and isinstance(product := json.loads(line), dict)
    ]
    if len(products) == 1:
        return products[0]
    addresses = {page_url.rstrip("/"), page.canonical.rstrip("/")}
    matched = []
    for product in products:
        url = _text(product.get("url"))
        if not url:
            continue
        try:
            address = urljoin(page_url, url).rstrip("/")
        except ValueError:
            continue
        if address in addresses:
            matched.append(product)
    return matched[0] if len(matched) == 1 else {}


def _objects(value: Any) -> Iterator[dict[str, Any]]:
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            yield item


def _offers(product: dict[str, Any]) -> Iterable[tuple[dict[str, Any], str, str]]:
    for offer in _objects(product.get("offers")):
        for item in (offer, *_objects(offer.get("offers"))):
            yield item, _text(item.get("name")), _text(item.get("sku"))
    for variant in _objects(product.get("hasVariant")):
        for offer in _objects(variant.get("offers")):
            yield (
                offer,
                _text(variant.get("name")) or _text(offer.get("name")),
                _text(offer.get("sku") or variant.get("sku")),
            )


def _availability(value: Any) -> str:
    code = _text(value).removeprefix("https://schema.org/").removeprefix("http://schema.org/")
    return AVAILABILITY.get(code, "")


def _record_stock(record: dict[str, Any] | None, declared: list[tuple[str, str, str]]) -> list[str]:
    stock: list[str] = []
    known = False
    for variant in _objects(record.get("variants") if record else None):
        name, sku = _text(variant.get("title")), _text(variant.get("sku"))
        availability = variant.get("availability")
        in_stock = availability.get("inStock") if isinstance(availability, dict) else None
        if isinstance(in_stock, bool):
            status = "in stock" if in_stock else "out of stock"
        else:
            matches = {
                status
                for other_name, other_sku, status in declared
                if (sku and sku == other_sku) or (name and name == other_name)
            }
            status = matches.pop() if len(matches) == 1 else ""
        known |= bool(status)
        if name or sku or status:
            stock.append(_label(name or sku, status or NOT_ON_PAGE))
    return stock if known else []


def _rating(value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    rating, scale, reviews = (
        _number(value.get(key)) for key in ("ratingValue", "bestRating", "reviewCount")
    )
    if reviews is not None and (reviews < 0 or not reviews.is_integer()):
        reviews = None
    if rating is None and reviews is None:
        return ""
    score = f"{rating:g}" if rating is not None else NOT_ON_PAGE
    if rating is not None and scale is not None:
        score += f"/{scale:g}"
    count = f"review count {NOT_ON_PAGE}"
    if reviews is not None:
        count = f"{int(reviews)} {'review' if reviews == 1 else 'reviews'}"
    return f"{score}; {count}"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError, OverflowError:
        return None
    return number if math.isfinite(number) else None


def _date(value: Any) -> str:
    written = _text(value)
    try:
        date.fromisoformat(written)
    except ValueError:
        return ""
    return written


def _label(name: str, value: str) -> str:
    return f"{name}: {value}" if name else value
