"""Keeping only this product's own text from its page. A cheap model copies out, word for
word, every passage about the product the page sells; each copied sentence is then matched
back to the page, so nothing the model made up or reworded is kept.

Tested on 70 saved shop pages: docs/scraping-test/copy-test/results.md. The matching rules
are those the test scored with (copy-test/scripts/copy_text.py, text-test/scripts/textnorm.py,
scripts/missing.py)."""

import difflib
import json
import math
import re
from collections.abc import Iterator, Sequence
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from gateway.types import Handoff

from .page import DECLARED_DATA_HEADING, schema_types

# How alike a copied sentence and a page sentence must be, from 0 to 1, to count as the
# same sentence with small changes, such as a fixed typo. The page's sentence is kept.
NEAR = 0.85
# How many page sentences, those sharing the most words with a copied one, are compared
# with it closely.
CANDIDATES = 25
# A run of text with no full stop, such as a list joined by spaces, is cut near this many
# characters, so a sentence copied from inside it can be matched.
LONGEST_SENTENCE = 300
# Bits shorter than this, normalised, aren't sentences: "Size:", "$34", "Add to cart".
SHORTEST_SENTENCE = 12
# Bound the buyers' words sent to the Producer. Both limits are applied after matching.
MAX_REVIEWS = 20
MAX_REVIEW_CHARS = 800

# Heading of the product's prices, which follow the copied text: Firecrawl's record's, else the
# one price the page declares. Prices in the shop's visible text are copied with their
# context; prices in raw declared data are taken out.
PRICES_HEADING = "\n\nPrices in the shop's own record of the product:\n"
OFFERS_HEADING = "Offers (the shop's own words):"
# How many options are named on a price's line; the rest are counted.
OPTIONS_NAMED = 10

# A markdown image, ![alt](url), and a markdown link, [text](url), its text kept in group 1.
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")

COPY_INSTRUCTIONS = """\
You clean the text of one shop's product page before it is given to an advert writer. The \
advert is about ONE product: the one this page sells (its name, link and the shop's own \
description are given). Product pages also carry text about OTHER products, and none of it \
may reach the advert.

Copy out, word for word as written on the page, every passage that describes this product: \
its name, what it is, materials or ingredients, sizes, fit, dimensions, how to use, \
benefits, claims, research and awards, specs, what's in the box, and its FAQ. If the page \
lets the shopper choose a colour, flavour, shade or size, those choices are part of this \
product. Text in tabs, accordions and "read more" blocks counts: it is all in the text you \
get. Copy exactly: do not fix, shorten, join or rephrase. One passage per paragraph or \
list item. Keep the price when it is in a sentence about this product.

Copy this product's offers in their own list: bundles and multi-buy deals of this product, \
sales and when they end, guarantees, warranty, shipping, returns, and pay-later. Include a \
site-wide offer only if a buyer of this product gets it. Copy each offer exactly, including \
its price and conditions where stated.

Copy buyers' review text and shoppers' own questions and answers about this product in \
their own list, one entry per review or question and answer. Copy only their words. Copy the \
shop's own answers about this product with the shop's text.

Do not copy text about other products, even single sentences inside a passage that is \
otherwise about this product: "you may also like", "shop the look", "pairs well with", \
"complete your purchase", "frequently bought together", bundles and kits built from other \
products, the rest of a collection, other flavours, scents, models or versions sold on \
their own pages, accessories sold separately, recipes or tips built around another product, \
and comparisons with the brand's other products. Also leave out navigation, cart, \
unrelated promotions, newsletter, cookie and footer text.

Both mistakes matter: leaving out real text about this product loses facts the advert \
needs, and copying text about another product puts the wrong product in the advert. Copy \
everything about this product and nothing else. Links are shown as [text](path); a passage \
whose link goes to another product's page is about that product.

Headings can mislead: a product FAQ or description can sit under a heading like "Shop the \
Collection" or "Got questions?". Judge each passage by what it says, not by its heading. \
The shop's or brand's own text can also sit after or between customer reviews: a brand \
story, a "why it's better" block, the shop's answers to questions. Judge each passage by \
who wrote it: keep the shop's words and the shoppers' words in their respective lists."""


class CopyHandoff(Handoff):
    product: str  # Product sold on this page.
    page_url: str
    shop_description: str  # The shop's own description, or "(none)".
    page_text: str


class CopiedText(BaseModel):
    product: str
    passages: list[str]
    # Saved copy answers from before these lists were added can still be replayed.
    offers: list[str] = Field(default_factory=list)
    reviews: list[str] = Field(default_factory=list)


def shorten_links(markdown: str) -> str:
    """The page's markdown as the copy model is given it: images carry no text, so they go,
    and each link is cut to its path, which still tells one product's page from another's."""
    markdown = IMAGE.sub(" ", markdown)
    return re.sub(
        r"\[([^\]]*)\]\(([^)\s]*)[^)]*\)",
        lambda link: f"[{link[1]}]({urlparse(link[2]).path or link[2][:60]})",
        markdown,
    )


def markdown_to_text(markdown: str) -> str:
    """Markdown as plain text: images gone, links as their words, no headings, bullets,
    table rules, emphasis or escapes."""
    markdown = IMAGE.sub(" ", markdown)
    markdown = LINK.sub(r"\1", markdown)
    markdown = re.sub(r"<[^>]+>", " ", markdown)
    markdown = re.sub(r"^\s{0,3}#{1,6}\s*", "", markdown, flags=re.M)
    markdown = re.sub(r"^\s*[-*+]\s+|^\s*\d+\.\s+", "", markdown, flags=re.M)
    markdown = re.sub(r"^\s*\|?[\s:|-]+\|?\s*$", "", markdown, flags=re.M)
    markdown = markdown.replace("|", "\n")
    markdown = re.sub(r"[*_`~]{1,3}", "", markdown)
    markdown = re.sub(r"\\([^\w\s])", r"\1", markdown)
    return re.sub(r"\\\s*$", "", markdown, flags=re.M)


def norm(text: str) -> str:
    """Text as it is compared: lower case, curly quotes made straight, no punctuation, one
    space between words."""
    text = IMAGE.sub(" ", text)
    text = LINK.sub(r"\1", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.casefold())).strip()


def sentences(text: str) -> list[str]:
    """`text` split into sentences, at . ! ? and line breaks. A long run with no full stop
    is cut at a space near LONGEST_SENTENCE characters; bits too short to be a sentence go."""
    found = []
    for piece in re.split(r"(?<=[.!?])\s+|\n+", text):
        piece = piece.strip()
        while len(piece) > LONGEST_SENTENCE:
            cut = piece.rfind(" ", 0, LONGEST_SENTENCE)
            cut = cut if cut > LONGEST_SENTENCE // 2 else LONGEST_SENTENCE
            found.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        found.append(piece)
    return [sentence for sentence in found if len(norm(sentence)) >= SHORTEST_SENTENCE]


def match_back(passages: list[str], page: str) -> list[str]:
    """The sentences of the copied `passages` that are on `page`, the page's plain text, in
    the order copied, each once. A sentence found on the page as it is is kept; one at least
    NEAR like a page sentence is kept as the page wrote it; anything else is dropped."""
    page_norm = norm(page)
    pool = sentences(page)
    pool_norm = [norm(sentence) for sentence in pool]
    pool_words = [set(sentence.split()) for sentence in pool_norm]
    kept: list[str] = []
    for passage in passages:
        for sentence in sentences(markdown_to_text(passage)):
            copied = norm(sentence)
            if copied in page_norm:
                found = sentence
            else:
                words = set(copied.split())
                likeliest = sorted(range(len(pool)), key=lambda i: -len(words & pool_words[i]))
                score, best = max(
                    (
                        (difflib.SequenceMatcher(None, copied, pool_norm[i]).ratio(), i)
                        for i in likeliest[:CANDIDATES]
                    ),
                    key=lambda compared: compared[0],
                    default=(0.0, -1),
                )
                if score < NEAR:
                    continue
                found = pool[best]
            if found not in kept:
                kept.append(found)
    return kept


def verbatim_passages(passages: list[str], page: str) -> list[str]:
    """Whole offers and reviews found in the page's plain text, ignoring line wrapping."""
    unwrapped_page = " ".join(page.split())
    kept: dict[str, None] = {}
    for passage in passages:
        # Raw HTML text can contain literal Markdown punctuation, as in L_Regular.
        for candidate in (passage, markdown_to_text(passage)):
            words = " ".join(candidate.split())
            if words and words in unwrapped_page:
                kept[words] = None
                break
    return list(kept)


def without_buyers_words(passages: list[str], reviews: list[str]) -> list[str]:
    """Exclude buyers' words even inside a combined, labelled or shortened passage."""
    buyer_phrases = {
        f" {words} "
        for review in reviews
        for piece in (review, *re.split(r"(?<=[.!?])\s+", review))
        if (words := norm(piece))
    }
    kept: list[str] = []
    for passage in passages:
        words = f" {norm(passage)} "
        if not any(phrase in words or words in phrase for phrase in buyer_phrases):
            kept.append(passage)
    return kept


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


def prices(
    record: dict[str, Any] | None,
    declared: str,
    *,
    products: Sequence[dict[str, Any]] = (),
) -> str:
    """Prefer the shop record's prices and fill in named options it did not price."""
    kept = _record_prices(record) if record is not None else {}
    if not kept:
        return declared_price(declared, products=products)

    record_names = {_name(name).casefold() for names in kept.values() for name in names}
    supplemented = False
    for price, names in _declared_options(declared, products).items():
        missing = [name for name in names if name.casefold() not in record_names]
        if missing:
            kept.setdefault(price, []).extend(missing)
            supplemented = True
    return _price_lines(kept, most_names=None if supplemented else OPTIONS_NAMED)


def declared_price(declared: str, *, products: Sequence[dict[str, Any]] = ()) -> str:
    """List named option prices for the identified product. When the page declares
    several products without identifying which is sold, keep only a common price."""
    return _price_lines(_declared_options(declared, products))


def _declared_options(declared: str, products: Sequence[dict[str, Any]]) -> dict[str, list[str]]:
    if products:
        options: dict[str, list[str]] = {}
        for product in products:
            for price, names in _declared_prices(product).items():
                kept = options.setdefault(price, [])
                kept.extend(name for name in names if name not in kept)
        return options
    if not declared:
        return {}
    products = [
        json.loads(line) for line in declared.removeprefix(DECLARED_DATA_HEADING).split("\n")
    ]
    if len(products) == 1:
        return _declared_prices(products[0])
    found: set[str] = set()
    for product in products:
        priced = _declared_prices(product)
        if not priced:
            return {}
        found.update(priced)
    return {found.pop(): []} if len(found) == 1 else {}


def _objects(value: Any) -> Iterator[dict[str, Any]]:
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            yield item


def _name(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _offers(
    value: Any, name: str = "", currency: Any = None
) -> Iterator[tuple[dict[str, Any], str, Any]]:
    for offer in _objects(value):
        offered = offer.get("itemOffered")
        option = (
            name
            or _name(offer.get("name"))
            or (_name(offered.get("name")) if isinstance(offered, dict) else "")
        )
        own_currency = offer.get("priceCurrency") or currency
        nested = list(_objects(offer.get("offers")))
        if nested:
            yield from _offers(nested, name, own_currency)
        else:
            yield offer, option, own_currency


def _declared_prices(product: dict[str, Any]) -> dict[str, list[str]]:
    """Price each offer and keep its declared option name, if available."""
    found: dict[str, list[str]] = {}
    offers = list(_offers(product.get("offers")))
    for variant in _objects(product.get("hasVariant")):
        offers.extend(_offers(variant.get("offers"), _name(variant.get("name"))))
    for offer, name, currency in offers:
        if "AggregateOffer" in schema_types(offer):
            low, high = _number(offer.get("lowPrice")), _number(offer.get("highPrice"))
            amount = low if low is not None and low == high else None
        else:
            amount = _number(offer.get("price"))
        if amount is not None:
            names = found.setdefault(_written(amount, currency), [])
            if name and name not in names:
                names.append(name)
    return found


def record_prices(record: dict[str, Any]) -> str:
    """PRICES_HEADING and each price in Firecrawl's `record` of the product, one line each,
    with the price it was before a sale and the options sold at it, or "" if it gives none.
    An option whose amount isn't a number is left out."""
    return _price_lines(_record_prices(record), most_names=OPTIONS_NAMED)


def _record_prices(record: dict[str, Any]) -> dict[str, list[str]]:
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
    return options


def _price_lines(options: dict[str, list[str]], *, most_names: int | None = None) -> str:
    if not options:
        return ""
    lines = []
    for price, names in options.items():
        named = "; ".join(names[:most_names])
        if most_names is not None and len(names) > most_names:
            named += f"; and {len(names) - most_names} more"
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
