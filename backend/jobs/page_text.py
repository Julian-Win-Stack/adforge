"""Classify blocks of product-page text and keep the shopper's words in page order."""

import json
import math
import re
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, StrictInt

from adforge.retry import OutsideServiceDown
from gateway.gateway import call_model
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Handoff,
    NotSetUp,
    RefusedForMoney,
    UnusableReply,
)

from . import selling_facts
from .page import DECLARED_DATA_HEADING, PAGE_TEXT_FOR_MODEL, Download, ProductPage, schema_types

if TYPE_CHECKING:
    from .models import Job

PURPOSE = "filter_page_text"
MAX_BLOCK_CHARS = 1200
MARKDOWN_PARAGRAPH_BREAK = re.compile(r"(\r?\n(?:[^\S\r\n]*\r?\n)+)")
PLAIN_LINE_BREAK = re.compile(r"(\r?\n(?:[^\S\r\n]*\r?\n)*)")

# Bound the buyers' words sent to the Producer.
MAX_REVIEWS = 20
MAX_REVIEW_CHARS = 800

# The prices follow the page text, from Firecrawl's record or the page's declared data.
PRICES_HEADING = "\n\nPrices in the shop's own record of the product:\n"
# How many options are named on a price's line; the rest are counted.
OPTIONS_NAMED = 10

# Inline Markdown links can have parentheses in the destination, as well as a title.
_INLINE_LINK = r"\[([^\[\]\r\n]*)\]\(((?:\\.|[^()\\\r\n]|\((?:\\.|[^()\\\r\n])*\))*)\)"
IMAGE = re.compile("!" + _INLINE_LINK)
LINK = re.compile(_INLINE_LINK)
_KEEP_WHOLE = "Kept all the page text without separating buyers' words."

_FILTER_BLOCK_RULES = """\
Read the product page like a shopper who just opened it. The numbered blocks contain the \
page's words in order. Keep everything the shop shows to sell what is on this page: its \
name, description, story, materials, sizes, options, FAQ, offers, bundles, sale banners, \
countdown text, shipping, returns, warranty, trust and top-bar lines, the makers' story, \
and order summaries inside the product's buy area. If the page sells two products \
together, keep both.

Mark as distractions only blocks that belong to rows sending shoppers to other products \
(including headings, names, and prices), ads for something else, the site menu, the \
footer, pop-ups and sign-up forms, and the site's cart, login and wishlist panels. Links \
show their destination paths so you can tell when a row leads to other product pages. \
When unsure, keep the block.

Mark buyers' reviews and shoppers' questions and their answers as buyers' words."""

FILTER_INSTRUCTIONS = (
    _FILTER_BLOCK_RULES
    + """ Give only \
the numbers of the distraction and buyers' words blocks, each in its own list. Leave the \
numbers of blocks to keep out of both lists."""
)

COMPARISON_FILTER_INSTRUCTIONS = (
    _FILTER_BLOCK_RULES
    + """
List the distraction and buyers' words block numbers separately. Leave the numbers of blocks
to keep out of both lists.

Also judge whether the page gives enough information to identify what it sells and compare
it as a product. If the read is mostly empty, a loading screen, a cookie wall, a bot check,
an error, or a category, collection, or search page that does not feature a product, set
unreadable_reason to one sentence explaining what the reader got. Otherwise set it to null."""
)


class NumberedPage(Handoff):
    product: str
    page_url: str
    blocks: dict[str, str]


class FilterAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    distractions: list[StrictInt]
    buyers_words: list[StrictInt]


class ComparisonFilterAnswer(FilterAnswer):
    unreadable_reason: str | None = None


@dataclass(frozen=True)
class FilteredPage:
    text: str
    reviews: list[str]
    selling_facts: selling_facts.SellingFacts
    fallback: str | None
    review_limit_notice: str | None
    unreadable_reason: str | None = None


def filter_page(
    download: Download,
    product_page: ProductPage,
    *,
    job: Job | None = None,
    record: dict[str, Any] | None = None,
    check_readability: bool = False,
) -> FilteredPage:
    """The shopper's text in page order, plus prices and declared data.

    The model classifies numbered blocks, and for comparisons also checks whether the
    read shows a product. Every word kept comes from the source.
    """
    markdown = download.markdown is not None
    source = product_page.words if download.markdown is None else download.markdown
    blocks = split_blocks(source, markdown=markdown)
    flags: FilterAnswer = FilterAnswer(distractions=[], buyers_words=[])
    fallback = None
    if sum(map(len, blocks)) > PAGE_TEXT_FOR_MODEL:
        fallback = f"The page text is too long to classify. {_KEEP_WHOLE}"
    elif blocks:
        try:
            flags = call_model(
                job=job,
                purpose=PURPOSE,
                instructions=(
                    COMPARISON_FILTER_INSTRUCTIONS if check_readability else FILTER_INSTRUCTIONS
                ),
                handoff=NumberedPage(
                    product=product_page.name,
                    page_url=download.final_url,
                    blocks={str(number): block.strip() for number, block in enumerate(blocks, 1)},
                ),
                output=ComparisonFilterAnswer if check_readability else FilterAnswer,
                pay_once=job is not None,
                # A comparison has no product for fallback notices. Keep the page whole
                # if its one classification call fails.
                single_attempt=job is None,
            )
        except (
            AnswerTookTooLong,
            BlockedBySafetyFilter,
            NotSetUp,
            OutsideServiceDown,
            RefusedForMoney,
            UnusableReply,
        ) as error:
            fallback = f"Removing distractions from the page text failed ({error}). {_KEEP_WHOLE}"
    words, reviews = keep_blocks(blocks, flags, markdown=markdown)
    reviews, omitted, shortened = cap_reviews(reviews)
    review_limit_notice = (
        f"Of the buyer review entries, the page limits omitted {omitted} and shortened "
        f"{shortened}. The Producer sees the review text that fit."
        if omitted or shortened
        else None
    )
    declared = selling_facts.declared_for_page(product_page, download.final_url)
    return FilteredPage(
        text=words + prices(record, product_page.declared) + declared_claims(declared),
        reviews=reviews,
        selling_facts=selling_facts.read(record, declared),
        fallback=fallback,
        review_limit_notice=review_limit_notice,
        unreadable_reason=flags.unreadable_reason
        if isinstance(flags, ComparisonFilterAnswer)
        else None,
    )


def split_blocks(text: str, *, markdown: bool) -> list[str]:
    """Split paragraphs of Markdown or lines of plain text, retaining their line breaks."""
    if not (text := text.strip()):
        return []
    boundary = MARKDOWN_PARAGRAPH_BREAK if markdown else PLAIN_LINE_BREAK
    parts = boundary.split(text)
    blocks: list[str] = []
    for part, after in zip(parts[::2], [*parts[1::2], ""], strict=True):
        if markdown:
            # Preserve the original paragraph boundary even when it held only an image.
            part = shorten_links(part)
            # An exceptionally long link can't fit in a block. Retain its visible label.
            part = LINK.sub(
                lambda link: link[1] if len(link[0]) > MAX_BLOCK_CHARS else link[0], part
            )
        spans = deque(LINK.finditer(part)) if markdown else deque()
        start = 0
        while len(part) - start > MAX_BLOCK_CHARS:
            # Prefer a space when one is nearby. Retain it to rejoin consecutive blocks.
            limit = start + MAX_BLOCK_CHARS
            cut = part.rfind(" ", start + MAX_BLOCK_CHARS // 2, limit) + 1 or limit
            while spans and spans[0].end() <= cut:
                spans.popleft()
            if spans and spans[0].start() < cut:
                # If the split lands inside a link, keep its label and path together.
                link = spans[0]
                cut = link.start() if link.start() > start else link.end()
            blocks.append(part[start:cut])
            start = cut
        blocks.append(part[start:] + after)
    return blocks


def keep_blocks(blocks: list[str], flags: FilterAnswer, *, markdown: bool) -> tuple[str, list[str]]:
    """Apply the numbered selections in page order. Ignore numbers outside the page."""
    distractions, buyers_words = set(flags.distractions), set(flags.buyers_words)
    kept, reviews = [], []
    for number, block in enumerate(blocks, 1):
        if number in distractions:
            continue
        if number in buyers_words:
            if review := (without_markdown_links(block) if markdown else block).strip():
                reviews.append(review)
        else:
            kept.append(block)
    words = "".join(kept)
    return (without_markdown_links(words) if markdown else words).strip(), reviews


def without_markdown_links(markdown: str) -> str:
    """Remove images and leave the visible text of links."""
    return LINK.sub(r"\1", IMAGE.sub(" ", markdown))


def shorten_links(markdown: str) -> str:
    """The page's Markdown as the filter model is given it: images carry no text, so they go,
    and each link is cut to its path, which still tells one product's page from another's."""
    markdown = IMAGE.sub(" ", markdown)

    def by_path(link: re.Match[str]) -> str:
        destination = link[2].strip()
        if destination.startswith("<") and ">" in destination:
            target = destination[1 : destination.index(">")]
        else:
            target = destination.split(maxsplit=1)[0] if destination else ""
        try:
            path = urlparse(target).path
        except ValueError:
            return link[1]
        return f"[{link[1]}]({path or '/'})"

    return LINK.sub(by_path, markdown)


def cap_reviews(reviews: list[str]) -> tuple[list[str], int, int]:
    """Keep at most MAX_REVIEWS reviews and MAX_REVIEW_CHARS characters of each,
    ending at a word boundary. Return the numbers left out and shortened."""
    kept: list[str] = []
    shortened = 0
    for review in reviews:
        if len(kept) == MAX_REVIEWS:
            break
        if len(review) > MAX_REVIEW_CHARS:
            cut = review.rfind(" ", 0, MAX_REVIEW_CHARS + 1)
            if cut == -1:
                continue
            review = review[:cut]
            shortened += 1
        kept.append(review)
    return kept, len(reviews) - len(kept), shortened


def prices(record: dict[str, Any] | None, declared: str) -> str:
    """PRICES_HEADING and the product's prices: its `record`'s, else the one price the page
    `declared` for it; "" if neither gives one."""
    return (record_prices(record) if record is not None else "") or declared_price(declared)


def declared_price(declared: str) -> str:
    """PRICES_HEADING and the one price the product data a page `declared` gives, as
    "24.99 USD": every offer's price, and an AggregateOffer's lowPrice when it is its
    highPrice too. "" when it gives none, or more than one, as one product's options at
    several prices or several products; and when it declares several products and one of
    them gives no price, as that one may be this product: which price is this product's
    can't be told."""
    if not declared:
        return ""
    found: set[str] = set()
    products = declared.removeprefix(DECLARED_DATA_HEADING).split("\n")
    for line in products:
        priced = _declared_prices(json.loads(line))
        if priced is None or (not priced and len(products) > 1):
            return ""
        found |= priced
    return f"{PRICES_HEADING}{found.pop()}" if len(found) == 1 else ""


def _declared_prices(product: dict[str, Any]) -> set[str] | None:
    """The prices one declared product's offers give, each as "24.99 USD"; None when one of
    them is a real range, from one price to another."""
    found: set[str] = set()
    offers = product.get("offers")
    for offer in offers if isinstance(offers, list) else [offers]:
        if not isinstance(offer, dict):
            continue
        if "AggregateOffer" in schema_types(offer):
            low, high = _number(offer.get("lowPrice")), _number(offer.get("highPrice"))
            amount = low if low is not None and low == high else None
            if amount is None and (low is not None or high is not None):
                return None
        else:
            amount = _number(offer.get("price"))
        if amount is not None:
            found.add(_written(amount, offer.get("priceCurrency")))
    return found


def record_prices(record: dict[str, Any]) -> str:
    """PRICES_HEADING and each price in Firecrawl's `record` of the product, one line each,
    with the price it was before a sale and the options sold at it, or "" if it gives none.
    An option whose amount isn't a number is left out."""
    variants = record.get("variants")
    options: dict[str, list[str]] = {}
    for variant in variants if isinstance(variants, list) else []:
        if not isinstance(variant, dict):
            continue
        price = _money(variant.get("price"))
        if price is None:
            continue
        sale = variant.get("sale")
        before = _money(sale.get("originalPrice")) if isinstance(sale, dict) else None
        if before is not None:
            price += f", was {before}"
        names = options.setdefault(price, [])
        name = str(variant.get("title") or "")
        if name and name not in names:
            names.append(name)
    if not options:
        return ""
    lines = []
    for price, names in options.items():
        named = "; ".join(names[:OPTIONS_NAMED])
        if len(names) > OPTIONS_NAMED:
            named += f"; and {len(names) - OPTIONS_NAMED} more"
        lines.append(f"{price}: {named}" if named else price)
    return PRICES_HEADING + "\n".join(lines)


def _money(price: Any) -> str | None:
    """A record's price, {"amount": 34, "currency": "USD"}, as "34.00 USD"; None if its
    amount isn't a number."""
    if not isinstance(price, dict):
        return None
    number = _number(price.get("amount"))
    return None if number is None else _written(number, price.get("currency"))


def _number(amount: Any) -> float | None:
    """A price's amount as a number, from a number or a numeral; None if it isn't one."""
    if isinstance(amount, bool) or not isinstance(amount, (int, float, str)):
        return None
    try:
        number = float(amount)
    except TypeError, ValueError:
        return None
    return number if math.isfinite(number) else None


def _written(number: float, currency: Any) -> str:
    written = f"{number:,.2f}"
    return f"{written} {currency}" if isinstance(currency, str) and currency else written


def declared_claims(products: list[dict[str, Any]]) -> str:
    """The product data a page declares, DECLARED_DATA_HEADING and one JSON object a line,
    with its price fields and individual buyer reviews taken out; "" stays ""."""
    lines = [
        json.dumps(_claim_fields(product), ensure_ascii=False)
        for product in products
        if not _buyer_data(product)
    ]
    return DECLARED_DATA_HEADING + "\n".join(lines) if lines else ""


def _buyer_data(value: Any) -> bool:
    return isinstance(value, dict) and any(
        isinstance(kind, str)
        and kind.rsplit("/", 1)[-1] in {"Review", "UserReview", "CriticReview", "QAPage"}
        for kind in schema_types(value)
    )


def _claim_fields(data: Any) -> Any:
    if isinstance(data, dict):
        return {
            key: _claim_fields(value)
            for key, value in data.items()
            if "price" not in key.casefold()
            and key.casefold() not in {"review", "reviews", "reviewbody"}
            and not _buyer_data(value)
        }
    if isinstance(data, list):
        return [_claim_fields(item) for item in data if not _buyer_data(item)]
    return data
