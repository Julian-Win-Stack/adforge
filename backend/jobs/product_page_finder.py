"""Finding a shop's own page for one product, from the shop's website, its name and the rough
name we know the product by (ADR 0054). A model searches the web for the page and code opens
what it answers; when that gives nothing, the shop's own product list is searched by name."""

import json
import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

import httpx
from bs4 import BeautifulSoup
from bs4.exceptions import ParserRejectedMarkup
from pydantic import BaseModel, Field

from adforge import monitoring
from adforge.retry import OutsideServiceDown
from gateway.gateway import call_model
from gateway.types import Handoff

from . import page

logger = logging.getLogger(__name__)

PURPOSE = "find_product_page"
NONE = "NONE"
INSTRUCTIONS = (
    "Find one product's own page on one shop's website by searching the web. You are given the "
    "website, the shop's name and the name we know the product by, which may be shortened. "
    "Answer with only the full link to that product's page on that website, or the single word "
    f"{NONE} if you cannot find it."
)

MAX_LIST_BYTES = 15_000_000
# A shop that doesn't answer is tried once more soon, not for minutes: the shop owner may be
# waiting on this search.
_RETRY_DELAYS = (2.0,)
_LONGEST_WAIT = 5.0
_LIST_PAGES = 4
_LIST_PAGE_SIZE = 250
# The most best sellers looked up one by one, when the shop's whole list doesn't name them.
_MOST_LOOKED_UP = 30
# A few best sellers may be gone; a shop that gives none of the first ones is not asked on.
_MOST_NOT_GIVEN = 3

# Every way a link from a model or a shop can turn out not to be readable.
_UNREADABLE = (
    page.PageUnreadable,
    OutsideServiceDown,
    httpx.HTTPError,
    httpx.InvalidURL,
    ParserRejectedMarkup,
    ValueError,
)


@dataclass(frozen=True)
class FoundProduct:
    link: str
    name: str
    photo: str  # Its main photo's link, or "" when the page declares none.


class ProductPageHandoff(Handoff):
    website: str
    shop_name: str
    product: str


class ProductPageAnswer(BaseModel):
    link: str = Field(description=f"The full link to the product's page, or {NONE}.")


def find_product_page(*, website: str, shop_name: str, product: str) -> FoundProduct | None:
    """The page of `product`, a rough name, on the shop's `website`, or None when neither the
    web search nor the shop's own list finds it. A failed search is None too, never raised.
    Call it outside a transaction, which a failure to save the model call would break."""
    try:
        shop = _shop_address(website)
    except ValueError as error:
        logger.info("%r is not a shop's website: %s", website, error)
        return None
    if not product.strip():
        return None
    answered = _or_none(lambda: _searched(shop, shop_name, product))
    found = _or_none(lambda: _opened(answered, shop)) if answered else None
    if found is None and (listed := _or_none(lambda: _listed(shop, product))):
        found = _or_none(lambda: _opened(listed, shop))
    return found


def _or_none[T](step: Callable[[], T | None]) -> T | None:
    """What `step` finds, or None when it fails in any way, told to the developer: the next
    step may still find the page."""
    try:
        return step()
    except Exception as error:
        monitoring.failed("product_page_step_failed", f"{type(error).__name__}: {error}")
        logger.warning("A step of finding a product's page failed", exc_info=True)
        return None


def _shop_address(website: str) -> str:
    """The shop's scheme and host, from its website written with or without the scheme."""
    website = website.strip()
    link = urlsplit(website if "://" in website else f"https://{website}")
    return page.product_link(f"{link.scheme}://{link.netloc}")


def _searched(shop: str, shop_name: str, product: str) -> str | None:
    """The link a model answers after searching the web, unchecked, or None. Asked once: when
    it is down or refuses, the shop's own list is quicker than its long retries."""
    answer = call_model(
        job=None,
        purpose=PURPOSE,
        instructions=INSTRUCTIONS,
        handoff=ProductPageHandoff(website=shop, shop_name=shop_name, product=product),
        output=ProductPageAnswer,
        single_attempt=True,
    )
    link = answer.link.strip()
    return None if link.upper() == NONE else link


def _opened(link: str, shop: str) -> FoundProduct | None:
    """The product at `link`, when it loads, is on the shop's own domain and is a product's
    page."""
    try:
        if not _same_site(page.product_link(link), shop):
            logger.info("%s is not on %s", link, shop)
            return None
        got = _downloaded(link, _RETRY_DELAYS)
        if not _same_site(got.final_url, shop):
            logger.info("%s leads to %s, not on %s", link, got.final_url, shop)
            return None
        product, is_products = _read(got)
    except _UNREADABLE as error:
        logger.info("%s could not be read: %s", link, error)
        return None
    if not is_products:
        logger.info("%s is not a product's page", got.final_url)
        return None
    return product


class NotOpened(Exception):
    """A pasted link that isn't a web page, or whose page isn't there."""


def product_at(link: str) -> FoundProduct:
    """The product on the page a shop owner pasted, on any site. They say it is their
    product, so the page needn't declare one. A page that turned us away or is down just now
    comes back with no name or photo: the chat reads pages in a real browser and may still
    get it. Asked once, since the owner is waiting. Raises NotOpened."""
    try:
        link = _without_tracking(page.product_link(link))
        return _read(_downloaded(link, ()))[0]
    except (page.PageRefused, OutsideServiceDown) as error:
        logger.info("%s could not be read: %s", link, error)
        return FoundProduct(link=link, name="", photo="")
    except _UNREADABLE as error:
        raise NotOpened(str(error)) from error


def product_named_at(link: str) -> FoundProduct | None:
    """The product at a link a shop wrote in an email, or None when the page isn't one
    product's own. A page that turns us away or is down just now counts when its address
    is one a product has."""
    try:
        link = _without_tracking(page.product_link(link))
        product, is_products = _read(_downloaded(link, ()))
    except (page.PageRefused, OutsideServiceDown) as error:
        logger.info("%s could not be read: %s", link, error)
        product = FoundProduct(link=link, name="", photo="")
        is_products = bool(_PRODUCT_ADDRESS.search(urlsplit(link).path))
    except _UNREADABLE as error:
        logger.info("%s could not be read: %s", link, error)
        return None
    return product if is_products and _same_site(product.link, link) else None


@dataclass(frozen=True)
class LookedAt:
    """What a link in a chat leads to. `product` when its page is one product's own, named as
    far as the page tells. `addresses` is every address of the page: the link, where it
    answered from and the one it names as its own. `told` is false when the site didn't let
    the app look, so the page may still be a product's."""

    product: FoundProduct | None
    addresses: tuple[str, ...]
    told: bool = True


def look_at(link: str) -> LookedAt:
    """What the link a shop owner sent leads to, by one plain download, which costs nothing.
    A page that turned us away or is down just now is a product's when its address is one a
    product has. Raises NotOpened for a link that opens no page."""
    if _on(link, _SOCIAL):
        return LookedAt(None, (link,))
    try:
        got = _downloaded(page.product_link(link), ())
        product, is_products = _read(got)
        canonical = page.parse(got).canonical
    except (page.PageRefused, OutsideServiceDown) as error:
        logger.info("%s could not be read: %s", link, error)
        if not _has_a_products_address(link):
            return LookedAt(None, (link,), told=False)
        return LookedAt(FoundProduct(link=_without_tracking(link), name="", photo=""), (link,))
    except _UNREADABLE as error:
        raise NotOpened(str(error)) from error
    addresses = tuple(dict.fromkeys(each for each in (link, got.final_url, canonical) if each))
    if not is_products and not _has_a_products_address(got.final_url):
        return LookedAt(None, addresses)
    return LookedAt(product, addresses)


# Sites of posts and videos: a link there is never a product's own page, whatever its address.
_SOCIAL = (
    "instagram",
    "tiktok",
    "facebook",
    "fb",
    "youtube",
    "youtu",
    "pinterest",
    "pin",
    "threads",
    "twitter",
    "x",
    "snapchat",
    "reddit",
    "linkedin",
    "vimeo",
)
# The short addresses marketplaces give a product's own page. Elsewhere they can be anything.
_MARKETPLACE_ADDRESS = {
    "amazon": re.compile(r"/dp/[^/]+", re.IGNORECASE),
    "ebay": re.compile(r"/itm/[^/]+", re.IGNORECASE),
    "etsy": re.compile(r"/listing/[^/]+", re.IGNORECASE),
    "walmart": re.compile(r"/ip/[^/]+", re.IGNORECASE),
    "target": re.compile(r"/p/[^/]+", re.IGNORECASE),
    "aliexpress": re.compile(r"/item/[^/]+", re.IGNORECASE),
}


def _has_a_products_address(link: str) -> bool:
    path = urlsplit(link).path
    return bool(_PRODUCT_ADDRESS.search(path)) or any(
        _on(link, (name,)) and address.search(path)
        for name, address in _MARKETPLACE_ADDRESS.items()
    )


def _on(link: str, names: tuple[str, ...]) -> bool:
    """Whether `link` is on a site of one of these names, in any country: www.amazon.co.uk is
    on "amazon", and my-amazon.shop isn't."""
    host = urlsplit(link).hostname or ""
    return any(
        re.search(rf"(?:^|\.){name}\.[a-z]{{2,3}}(?:\.[a-z]{{2}})?$", host) for name in names
    )


_PRODUCT_ADDRESS = re.compile(r"/products?/[^/]+", re.IGNORECASE)


def _downloaded(link: str, retry_delays: tuple[float, ...]) -> page.Download:
    return page.download(
        _without_tracking(link),
        max_bytes=page.MAX_PAGE_BYTES,
        what="product page",
        retry_delays=retry_delays,
        longest_wait=_LONGEST_WAIT,
    )


def _read(got: page.Download) -> tuple[FoundProduct, bool]:
    """The product a downloaded page shows, and whether the page is that product's own."""
    read = page.parse(got, only_page_product=True, ignoring_query=True)
    soup = BeautifulSoup(got.content, "html.parser", from_encoding=got.charset)
    declared = bool(read.declared or read.product_groups)
    product = FoundProduct(
        link=_without_tracking(got.final_url),
        name=read.name if declared else _meta(soup, "og:title") or read.name,
        photo=read.photo_urls[0] if read.photo_urls else "",
    )
    return product, _is_products(got.final_url, soup, declared=declared)


def _is_products(link: str, soup: BeautifulSoup, *, declared: bool) -> bool:
    """Whether the page at `link` is one product's own: not the shop's home page, where a
    removed product often leads and a featured one is declared, nor an article about one."""
    if not urlsplit(link).path.strip("/"):
        return False
    kind = _meta(soup, "og:type").lower()
    if kind in ("product", "og:product"):
        return True
    if kind == "article" and not any(each.get("url") for each in page.declared_products(soup)):
        return False
    return declared


def _same_site(link: str, shop: str) -> bool:
    return page.site_of(urlsplit(link)) == page.site_of(urlsplit(shop))


def _meta(soup: BeautifulSoup, name: str) -> str:
    tag = soup.find("meta", property=name)
    content = tag.get("content") if tag else None
    return " ".join(content.split()) if isinstance(content, str) else ""


def _without_tracking(link: str) -> str:
    """`link` without the marks of where a visitor came from, such as a search's own."""
    parts = urlsplit(link)
    given = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(key, value) for key, value in given if not page.is_tracking(key)]
    if kept == given:
        return link
    return parts._replace(query=urlencode(kept)).geturl()


# --- The shop's own list ----------------------------------------------------------------------


def _listed(shop: str, product: str) -> str | None:
    """The page of `product` by the shop's own product list (Shopify's): the first in
    best-seller order with that name once cleaned, else the only one whose title holds every
    word of it. A shop that stops answering partway is not asked on."""
    wanted, words = _folded(product), _words(product)
    # Unless we know the product as one of these, a title that is one is not the product.
    extras_too = _EXTRA.search(product)
    looser = []
    seen = set()
    try:
        for handle, title in _by_best_selling(shop):
            if handle in seen:
                continue
            seen.add(handle)
            if _EXTRA.search(title) and not extras_too:
                continue
            if _folded(cleaned(title)) == wanted:
                return _product_link(shop, handle)
            if words and words <= _words(title):
                looser.append(handle)
    except OutsideServiceDown as error:
        logger.info("%s stopped answering: %s", shop, error)
        return None
    return _product_link(shop, looser[0]) if len(looser) == 1 else None


def _product_link(shop: str, handle: str) -> str:
    return f"{shop}/products/{quote(handle)}"


def _by_best_selling(shop: str) -> Iterator[tuple[str, str]]:
    """Each product's handle and title, best sellers first, then the whole list, which names
    those again."""
    titles = _all_titles(shop)
    looked_up = not_given = 0
    for handle in _best_selling(shop):
        if handle in titles:
            yield handle, titles[handle]
        elif looked_up < _MOST_LOOKED_UP and not_given < _MOST_NOT_GIVEN:
            looked_up += 1
            record = _json(f"{_product_link(shop, handle)}.js")
            if isinstance(record, dict) and isinstance(record.get("title"), str):
                yield handle, record["title"]
            else:
                not_given += 1
    yield from titles.items()


def _best_selling(shop: str) -> list[str]:
    content = _content(f"{shop}/collections/all?sort_by=best-selling") or b""
    # A name with a dot after it is a picture's file, not a product.
    linked = re.findall(r"/products/([^/?#\"'\\\s<>.&]++)(?!\.)", content.decode("utf-8", "ignore"))
    return list(dict.fromkeys(unquote(handle) for handle in linked))


def _all_titles(shop: str) -> dict[str, str]:
    titles: dict[str, str] = {}
    for number in range(1, _LIST_PAGES + 1):
        listed = _json(f"{shop}/products.json?limit={_LIST_PAGE_SIZE}&page={number}")
        products = listed.get("products") if isinstance(listed, dict) else None
        if not isinstance(products, list):
            break
        for each in products:
            if (
                isinstance(each, dict)
                and isinstance(each.get("handle"), str)
                and isinstance(each.get("title"), str)
            ):
                titles.setdefault(each["handle"], each["title"])
        if len(products) < _LIST_PAGE_SIZE:
            break
    return titles


def _json(url: str) -> Any:
    try:
        return json.loads(_content(url) or b"null")
    except ValueError:
        return None


def _content(url: str) -> bytes | None:
    try:
        return page.download(
            url,
            max_bytes=MAX_LIST_BYTES,
            what="shop's product list",
            retry_delays=_RETRY_DELAYS,
            longest_wait=_LONGEST_WAIT,
        ).content
    except OutsideServiceDown:
        raise
    except _UNREADABLE as error:
        logger.info("%s could not be read: %s", url, error)
        return None


# What the outreach finder skips, and what it cuts from a shop's title to get the rough name
# our first email uses. Kept as it was there, so the same title gives the same name.
_EXTRA = re.compile(
    r"gift.?card|shipping|protection|insurance|warranty|route|sample|donat|engraving on"
    r"|extender|add.?on|wrap|wholesale|bundle|build your own|subscription",
    re.IGNORECASE,
)
_TITLE_ENDS = re.compile("\\s[-\u2013\u2014|]\\s|\\(|,|\\||\\sfor\\s|\\sFit\\s")
_SIZE = re.compile(
    r"\b\d+(\.\d+)?\s?(oz|ml|g|lb|lbs|pc|pcs|pack|ct|inch|in|mm|cm|kt|k)\b", re.IGNORECASE
)
_METAL = re.compile(
    r"\b(14k|18k|10k|14kt|925|sterling silver|gold[- ]plated|gold filled|solid gold|platinum)\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\b(19|20)\d\d(-up)?\b")


def cleaned(title: str) -> str:
    """The rough name of a product, from the title its shop gives it."""
    name = _TITLE_ENDS.split(title.replace('"', "").strip())[0].strip()
    for cut in (_SIZE, _METAL, _YEAR):
        name = cut.sub("", name)
    return " ".join(name.split()).strip(" -*:")


def _folded(name: str) -> str:
    return " ".join(name.split()).casefold()


def _words(name: str) -> set[str]:
    return set(re.findall(r"\w+", name.casefold()))
