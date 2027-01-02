"""Read the shop's structured selling facts from the data already fetched for page reading."""

import json
import math
import re
from collections.abc import Iterable, Iterator
from typing import Any, TypedDict

from .page import DECLARED_DATA_HEADING, ProductPage, matching_products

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


def read(record: dict[str, Any] | None, products: list[dict[str, Any]]) -> SellingFacts:
    """Facts from the shop's record and the declared data of this product."""
    declared_stock = [
        (name, sku, status)
        for product in products
        for offer, name, sku in _offers(product)
        if (status := _availability(offer.get("availability")))
    ]
    stock = _stock(record, declared_stock)
    ratings = {score for product in products if (score := _rating(product.get("aggregateRating")))}
    return {
        "stock": list(dict.fromkeys(stock)),
        "rating": ratings.pop() if len(ratings) == 1 else "",
    }


def declared_for_page(page: ProductPage, page_url: str) -> list[dict[str, Any]]:
    """Use explicitly linked declarations, or a sole declaration with no stated URL."""
    listed = page.declared.removeprefix(DECLARED_DATA_HEADING)
    products = [
        product
        for line in listed.split("\n")
        if line and isinstance(product := json.loads(line), dict)
    ]
    products.extend(group for group in page.product_groups if group not in products)
    return matching_products(products, page_url, page.canonical)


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


def _stock(record: dict[str, Any] | None, declared: list[tuple[str, str, str]]) -> list[str]:
    """Keep the shop-record variants first, followed by stock declared for any others."""
    stock: list[str] = []
    matched: set[int] = set()
    for variant in _objects(record.get("variants") if record else None):
        name, sku = _text(variant.get("title")), _text(variant.get("sku"))
        same_variant = [
            (index, status)
            for index, (other_name, other_sku, status) in enumerate(declared)
            if (sku == other_sku if sku and other_sku else bool(name and name == other_name))
        ]
        matched.update(index for index, _ in same_variant)
        availability = variant.get("availability")
        in_stock = availability.get("inStock") if isinstance(availability, dict) else None
        if isinstance(in_stock, bool):
            status = "in stock" if in_stock else "out of stock"
        else:
            statuses = {status for _, status in same_variant}
            status = statuses.pop() if len(statuses) == 1 else ""
        if not name:
            names = {declared[index][0] for index, _ in same_variant if declared[index][0]}
            if len(names) == 1:
                name = names.pop()
        if name or sku or status:
            stock.append(_label(name or sku, status or NOT_ON_PAGE))
    stock.extend(
        _label(name or sku, status)
        for index, (name, sku, status) in enumerate(declared)
        if index not in matched
    )
    return stock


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


_SCORE_AND_COUNT = re.compile(r"([\d.]+)(?:/([\d.]+))?; (\d+) reviews?")


def strong_rating(rating: str) -> bool:
    """Whether `rating`, as `_rating` writes it, is 4 of 5 or better from 5 reviews or more.
    Another scale is held to the same share, and a page that names none means 5. A missing score
    or count, or a score above its scale, can't show that it is."""
    found = _SCORE_AND_COUNT.fullmatch(rating)
    if found is None:
        return False
    score, scale, reviews = float(found[1]), float(found[2] or 5), int(found[3])
    return 0 < score <= scale and score * 5 >= scale * 4 and reviews >= 5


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


def _label(name: str, value: str) -> str:
    return f"{name}: {value}" if name else value
