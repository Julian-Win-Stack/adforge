"""The shop branding the accepted page itself identifies."""

import json
import re
from collections.abc import Iterable, Iterator
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag
from tinycss2.color3 import parse_color  # type: ignore[import-untyped]

_HEADER_LOGOS = (
    ':is(header, [role="banner"]) :is(img[alt*="logo" i], img[class*="logo" i], '
    'img[id*="logo" i], [class*="logo" i] img, [id*="logo" i] img)'
)
_SHOP_TYPES = {"Organization", "Corporation", "LocalBusiness", "Store", "OnlineStore"}
MAX_LOGO_BYTES = 2_000_000
MOST_LOGO_URLS = 3


def logo_urls(soup: BeautifulSoup, page_url: str) -> tuple[str, ...]:
    """Logo links from a marked header image, an organisation, or a logo-specific meta tag."""
    raw: list[Any] = [source for img in soup.select(_HEADER_LOGOS) for source in _sources(img)]
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            declared = json.loads(script.get_text())
        except json.JSONDecodeError, RecursionError:
            continue
        for item in _nodes(declared):
            kinds = item.get("@type")
            for kind in kinds if isinstance(kinds, list) else [kinds]:
                if isinstance(kind, str) and kind.rstrip("/").rsplit("/", 1)[-1] in _SHOP_TYPES:
                    logo = item.get("logo")
                    if isinstance(logo, dict):
                        logo = logo.get("url") or logo.get("contentUrl")
                    raw.append(logo)
                    break
    raw.extend(
        tag.get("content")
        for tag in soup.select('meta[property="og:logo"], meta[property="og:logo:url"]')
    )
    return _web_urls(raw, page_url)


def with_current_sources(
    logos: tuple[str, ...], pictures: Iterable[dict[str, Any]], page_url: str
) -> tuple[str, ...]:
    """A numbered image's currentSrc belongs to the logo if any of its sources matches."""
    from .photos import same_key

    keys = {same_key(url) for url in logos}
    found = dict.fromkeys(logos)
    for image in pictures:
        urls = _web_urls(
            [image.get("src"), image.get("dataSrc"), *_candidates(image.get("srcset"))], page_url
        )
        if any(same_key(url) in keys for url in urls):
            found.update(dict.fromkeys(urls))
    return tuple(found)


def _web_urls(raw: Iterable[Any], page_url: str) -> tuple[str, ...]:
    urls: dict[str, None] = {}
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            url = urljoin(page_url, value.strip())
            parsed = urlsplit(url)
        except ValueError:
            continue
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            urls[url] = None
    return tuple(urls)


def _sources(img: Tag) -> Iterator[Any]:
    """Keep the original, lazy, current and responsive sources of this header logo."""
    for name in ("currentsrc", "data-current-src", "data-src", "data-original", "src"):
        yield img.get(name)
    yield from _srcset(img)
    if (picture := img.find_parent("picture")) is not None:
        for source in picture.find_all("source"):
            yield from _srcset(source)


def _srcset(tag: Tag) -> Iterator[str]:
    for name in ("srcset", "data-srcset"):
        yield from _candidates(tag.get(name))


def _candidates(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        for candidate in re.split(r"(?<=[wx]),\s*|,\s+", value):
            words = candidate.split()
            if words and not words[0].startswith("data:"):
                yield words[0]


def _nodes(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        for item in value:
            yield from _nodes(item)
    elif isinstance(value, dict):
        yield value
        graph = value.get("@graph")
        if isinstance(graph, list):
            yield from _nodes(graph)


def hex_colours(paint: list[str]) -> list[str]:
    return list(dict.fromkeys(colour for value in paint if (colour := _hex(value)) is not None))[:3]


def _hex(value: str) -> str | None:
    parsed = parse_color(value)
    if parsed is None or isinstance(parsed, str) or parsed.alpha != 1:
        return None
    return "#" + "".join(
        f"{max(0, min(255, round(component * 255))):02x}" for component in parsed[:3]
    )
