"""Fetching a product page with a plain HTTP request and pulling out its text and photos.
Firecrawl (jobs/firecrawl.py) reads pages in a real browser; this plain download is what
reads them when it can't, and what fetches every photo."""

import ipaddress
import json
import socket
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, parse_qsl, urlencode, urljoin, urlparse, urlsplit

import httpx
from bs4 import BeautifulSoup
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

from adforge import monitoring
from adforge.retry import OutsideServiceDown, retry_after, with_retries

from . import page_branding
from .page_source import current_source
from .photo_urls import same_key

MAX_PAGE_BYTES = 5_000_000
MAX_PHOTO_BYTES = 15_000_000
# The most product photos a job keeps from its page, and a user may attach to one message.
MAX_PHOTOS = 50
MAX_REDIRECTS = 10
# How much page text a model is sent.
PAGE_TEXT_FOR_MODEL = 200_000
DECLARED_DATA_HEADING = "\n\nProduct data the page declares for search engines:\n"


def product_link(link: str) -> str:
    """Validate a product-page URL with the same limits before either kind of read."""
    if len(link) > 2000:
        raise ValueError("it is over 2,000 characters, too long to be stored")
    try:
        URLValidator(schemes=["http", "https"])(link)
    except ValidationError:
        raise ValueError(f'"{link}" isn\'t a link to a web page') from None
    return link


def site_of(link: SplitResult) -> str:
    """The site a link, split with `urlsplit`, is on: its host, lower-cased, without a
    leading "www.". `urlsplit` raises ValueError for a link too broken to split, such as one
    with a half-written address."""
    return (link.hostname or "").lower().removeprefix("www.")


# Query parameters that say where a visitor came from, not which product a page is for.
_TRACKING_PREFIXES = ("utm_",)
_TRACKING = frozenset({"fbclid", "gclid", "msclkid", "srsltid", "ref", "_pos", "_sid", "_ss"})


def is_tracking(parameter: str) -> bool:
    return parameter.lower() in _TRACKING or parameter.lower().startswith(_TRACKING_PREFIXES)


def same_product(link: str, other: str) -> bool:
    """Whether two links are to the same product's page: the same address, whatever its
    scheme, a leading "www.", a trailing slash, a place on the page (#...) or the
    parameters that only track where a visitor came from. Any other difference, a parameter
    that picks the product among them, is another product."""
    return _product_address(link) == _product_address(other)


def _product_address(link: str) -> tuple[str, str, str]:
    parts = urlsplit(link.strip())
    host = site_of(parts)
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not is_tracking(key)
    )
    return host, parts.path.rstrip("/") or "/", urlencode(query)


# Some shops turn away requests that don't look like they come from a browser.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/140.0 Safari/537.36"
    ),
    "Accept-Language": "en",
}


class PageUnreadable(Exception):
    """The page can't be read, and trying again won't help. The message is one sentence
    saying why, written for the user."""


class PageRefused(PageUnreadable):
    """The site turned our plain request away (401 or 403). The page may still be there for a
    real browser, so Firecrawl may read it."""


@dataclass(frozen=True)
class Download:
    final_url: str  # Where redirects ended up; the same as the request's URL if none.
    content: bytes
    content_type: str
    charset: str | None
    # The page as Firecrawl wrote it out in markdown, links and images included. None when
    # the page came from a plain download.
    markdown: str | None = None


@dataclass(frozen=True)
class ProductPage:
    text: str  # The words a visitor sees, then the declared product data.
    words: str  # Only the words a visitor sees.
    declared: str  # DECLARED_DATA_HEADING and the declared product data, or "" if none.
    photo_urls: list[str]
    name: str  # The declared product's name, else the page's title, else "".
    # The address the page names as its own (rel=canonical, else og:url), made whole, or "".
    canonical: str = ""
    # Kept separately so ProductGroup and variant prices do not change how a price is picked.
    product_groups: list[dict[str, Any]] = field(default_factory=list)
    shop_logo_urls: tuple[str, ...] = ()


def download(
    url: str,
    *,
    max_bytes: int,
    what: str,
    retry_delays: Sequence[float] | None = None,
    longest_wait: float | None = None,
) -> Download:
    """GET `url`, retrying while the site is down, as `with_retries` does with `retry_delays`
    and `longest_wait`. `what` names the thing fetched, such as "product page", for the
    reasons given. Raises PageUnreadable for answers that won't change, like 404, and
    OutsideServiceDown if the site stays down."""

    if source := current_source():
        return source.download(url, max_bytes=max_bytes, what=what)

    def take(response: httpx.Response, current: str) -> Download:
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > max_bytes:
                raise PageUnreadable(
                    f"{current} is too big to be a {what}, at over {max_bytes:,} bytes."
                )
        return Download(
            final_url=current,
            content=bytes(content),
            content_type=_content_type(response),
            charset=response.charset_encoding,
        )

    return _fetched(url, take, retry_delays, longest_wait)


class TooLongToFetch(PageUnreadable):
    """A file that went past the most bytes or the most seconds a fetch to a file allows."""


@dataclass(frozen=True)
class Fetched:
    """A file fetched to disk: where redirects ended up and what the site said it is."""

    final_url: str
    content_type: str


def download_to(url: str, file: Path, *, max_bytes: int, most_seconds: float, what: str) -> Fetched:
    """GET `url` into `file`, never holding it in memory, retrying while the site is down.
    Raises TooLongToFetch when it passes `max_bytes` or takes over `most_seconds` in all, and
    else as `download` does."""

    if source := current_source():
        return source.download_to(
            url, file, max_bytes=max_bytes, most_seconds=most_seconds, what=what
        )

    def take(response: httpx.Response, current: str) -> Fetched:
        started = time.monotonic()
        written = 0
        with file.open("wb") as kept:
            for chunk in response.iter_bytes():
                written += len(chunk)
                if written > max_bytes:
                    raise TooLongToFetch(
                        f"{current} is too big to be a {what}, at over {max_bytes:,} bytes."
                    )
                if time.monotonic() - started > most_seconds:
                    raise TooLongToFetch(
                        f"{current} took over {most_seconds:g} s to fetch as a {what}."
                    )
                kept.write(chunk)
        return Fetched(final_url=current, content_type=_content_type(response))

    return _fetched(url, take)


def _content_type(response: httpx.Response) -> str:
    return str(response.headers.get("content-type", "")).split(";")[0].strip()


def _fetched[T](
    url: str,
    take: Callable[[httpx.Response, str], T],
    retry_delays: Sequence[float] | None = None,
    longest_wait: float | None = None,
) -> T:
    """GET `url`, following redirects by hand and retrying while the site is down, and give
    back what `take` makes of the answer, given where the redirects ended up."""

    def attempt() -> T:
        current = url
        # Redirects are followed by hand so every hop gets checked.
        for _ in range(MAX_REDIRECTS + 1):
            check_where_it_points(current)
            try:
                with httpx.stream("GET", current, headers=HEADERS, timeout=20) as response:
                    if response.is_redirect:
                        location = (response.headers.get("location") or "").strip()
                        if not location:
                            raise PageUnreadable(
                                f"{current} answered {response.status_code} without a location."
                            )
                        current = urljoin(current, location)
                        continue
                    status = f"{response.status_code} {response.reason_phrase}".strip()
                    if response.status_code == 429 or response.status_code >= 500:
                        raise OutsideServiceDown(
                            f"{current} answered {status}",
                            retry_after=retry_after(response.headers),
                        )
                    if response.status_code >= 400:
                        turned_away = response.status_code in (401, 403)
                        raise (PageRefused if turned_away else PageUnreadable)(
                            f"{current} answered {status}, so trying again won't help."
                        )
                    return take(response, current)
            except httpx.TransportError as error:
                raise OutsideServiceDown(f"{current} could not be reached: {error}") from error
        raise PageUnreadable(f"{url} redirected more than {MAX_REDIRECTS} times.")

    return with_retries(attempt, delays=retry_delays, longest_wait=longest_wait)


def check_where_it_points(url: str) -> None:
    """Look the link's host up, and refuse links to this machine or a private network (like
    localhost or a cloud's settings address), so a pasted link can't make the server reach
    places only it can see. A host that changes its address between this check and the
    fetch (DNS rebinding) could still get through."""
    if source := current_source():
        return source.check_where_it_points(url)
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PageUnreadable(f"{url} is not a web link.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = socket.getaddrinfo(parsed.hostname, port, proto=socket.IPPROTO_TCP)
    except ValueError as error:  # A port that isn't a number, or out of range.
        raise PageUnreadable(f"{url} is not a web link.") from error
    except socket.gaierror as error:
        if error.errno in _NO_SUCH_HOST:
            raise PageUnreadable(
                f"{parsed.hostname} doesn't exist, so the link can't be opened. Check it for typos."
            ) from error
        raise OutsideServiceDown(f"{url} could not be looked up: {error}") from error
    if settings.FETCH_PRIVATE_ADDRESSES:
        return
    for *_, sockaddr in addresses:
        address = ipaddress.ip_address(str(sockaddr[0]).split("%")[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if not address.is_global:
            raise PageUnreadable(
                f"{url} leads to a private network address, which is never fetched."
            )


# Lookup answers meaning the name has no address, as opposed to the lookup itself failing.
_NO_SUCH_HOST = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}


def parse(
    page: Download, *, only_page_product: bool = False, ignoring_query: bool = False
) -> ProductPage:
    """The page text is the words a visitor sees, then the product data the page declares
    for search engines, where the price, brand and stock are sometimes the only copy.
    A comparison only uses declarations matched to this product page (`matching_products`)."""
    soup = BeautifulSoup(page.content, "html.parser", from_encoding=page.charset)
    declaring = declared_products(soup)
    canonical = _canonical(soup, page.final_url)
    if only_page_product:
        declaring = matching_products(
            declaring, page.final_url, canonical, ignoring_query=ignoring_query
        )
    products = [item for item in declaring if "Product" in schema_types(item)]
    groups = [item for item in declaring if "ProductGroup" in schema_types(item)]
    described = products or groups
    logo_urls = page_branding.logo_urls(soup, page.final_url)
    logo_keys = {same_key(url) for url in logo_urls}
    photo_urls = [
        url
        for url in _photo_urls(soup, described, page.final_url)
        if same_key(url) not in logo_keys
    ]
    name = _first_text(product.get("name") for product in described) or _title(soup)
    for hidden in soup(["script", "style", "noscript", "template", "svg"]):
        hidden.decompose()
    words = soup.get_text("\n", strip=True)
    declared = ""
    if products:
        listed = "\n".join(json.dumps(product, ensure_ascii=False) for product in products)
        declared = f"{DECLARED_DATA_HEADING}{listed}"
    return ProductPage(
        text=words + declared,
        words=words,
        declared=declared,
        photo_urls=photo_urls,
        name=name,
        canonical=canonical,
        product_groups=groups,
        shop_logo_urls=logo_urls,
    )


def matching_products(
    products: list[dict[str, Any]], page_url: str, canonical: str, *, ignoring_query: bool = False
) -> list[dict[str, Any]]:
    """Use explicitly linked declarations, or a sole declaration with no stated URL. With
    `ignoring_query`, also a sole one whose URL differs from the page's only by its query."""
    addresses = {page_url.rstrip("/"), canonical.rstrip("/")}
    matched = []
    nearly = []
    for product in products:
        url = product.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        try:
            address = urljoin(page_url, url.strip()).rstrip("/")
        except ValueError:
            continue
        if address in addresses:
            matched.append(product)
        elif _without_query(address) in {_without_query(each) for each in addresses if each}:
            nearly.append(product)
    if matched:
        return matched
    if ignoring_query and len(nearly) == 1:
        return nearly
    return products if len(products) == 1 and not products[0].get("url") else []


def _without_query(address: str) -> str:
    return address.partition("#")[0].partition("?")[0].rstrip("/")


def _canonical(soup: BeautifulSoup, final_url: str) -> str:
    """The address the page says is its own: its canonical link, else its og:url."""
    declared = [link.get("href") for link in soup.find_all("link", rel="canonical")] + [
        meta.get("content") for meta in soup.find_all("meta", property="og:url")
    ]
    address = _first_text(declared)
    return urljoin(final_url, address) if address else ""


def _first_text(values: Iterable[Any]) -> str:
    """The first of `values` that is a string with words in it, its spaces tidied."""
    for value in values:
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return ""


def _title(soup: BeautifulSoup) -> str:
    return _first_text([soup.title.get_text()]) if soup.title else ""


def for_model(page_text: str) -> str:
    """Enough of the page text to judge from, without paying to send a whole bloated page.
    A long page loses the end of its words first. A sale deadline comes from visible copy."""
    if len(page_text) <= PAGE_TEXT_FOR_MODEL and '"priceValidUntil":' not in page_text:
        return page_text
    words, heading, declared = page_text.partition(DECLARED_DATA_HEADING)
    # A Product saved before the parser dropped the field can still have it in its text.
    if '"priceValidUntil":' in declared:
        declared = "\n".join(_without_declared_deadline(line) for line in declared.split("\n"))
    declared_part = (heading + declared)[:PAGE_TEXT_FOR_MODEL]
    return words[: PAGE_TEXT_FOR_MODEL - len(declared_part)] + declared_part


def _without_declared_deadline(line: str) -> str:
    """Drop hidden sale deadlines from any nested offer in the page's declared data."""
    if '"priceValidUntil":' not in line:
        return line

    try:
        data = json.loads(line, object_hook=_without_deadline)
    except json.JSONDecodeError:
        from .notices import SAVED_DECLARED_DATA_UNREADABLE

        monitoring.failed(
            SAVED_DECLARED_DATA_UNREADABLE.name,
            "A saved product declaration could not be read and was left out of the page view.",
        )
        return ""
    return json.dumps(data, ensure_ascii=False)


def _without_deadline(obj: dict[str, Any]) -> dict[str, Any]:
    obj.pop("priceValidUntil", None)
    return obj


def declared_products(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """Schema.org Product and ProductGroup objects from the page's JSON-LD blocks."""
    products: list[dict[str, Any]] = []
    decoder = json.JSONDecoder(object_hook=_without_deadline)
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data, _ = decoder.raw_decode(script.get_text().lstrip())
        except json.JSONDecodeError:
            continue
        products.extend(_products(data))
    return products


def _photo_urls(soup: BeautifulSoup, products: list[dict[str, Any]], page_url: str) -> list[str]:
    """Product photos the shop itself declares: schema.org Product images, then og:image."""
    found = [url for product in products for url in _image_urls(product.get("image"))]
    for meta in soup.find_all("meta", property="og:image"):
        content = meta.get("content")
        if isinstance(content, str):
            found.append(content)

    urls: list[str] = []
    for raw in found:
        url = urljoin(page_url, raw.strip())
        if urlparse(url).scheme in ("http", "https") and url not in urls:
            urls.append(url)
    return urls[:MAX_PHOTOS]


def _products(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [product for item in data for product in _products(item)]
    if not isinstance(data, dict):
        return []
    if "@graph" in data:
        return _products(data["@graph"])
    return [data] if any(kind in ("Product", "ProductGroup") for kind in schema_types(data)) else []


def schema_types(data: dict[str, Any]) -> list[Any]:
    """The schema.org types a JSON-LD object declares: its "@type", one or a list."""
    kind = data.get("@type")
    return kind if isinstance(kind, list) else [kind]


def _image_urls(image: Any) -> list[str]:
    if isinstance(image, str):
        return [image]
    if isinstance(image, dict):
        return _image_urls(image.get("url") or image.get("contentUrl"))
    if isinstance(image, list):
        return [url for item in image for url in _image_urls(item)]
    return []
