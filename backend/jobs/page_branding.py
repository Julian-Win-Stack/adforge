"""The shop branding the accepted page itself identifies."""

import json
from collections.abc import Iterator
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from tinycss2 import parse_declaration_list  # type: ignore[import-untyped]
from tinycss2.color3 import parse_color  # type: ignore[import-untyped]

_HEADER_LOGOS = (
    ':is(header, [role="banner"]) :is(img[alt*="logo" i], img[class*="logo" i], '
    'img[id*="logo" i], [class*="logo" i] img, [id*="logo" i] img)'
)
_SHOP_TYPES = {"Organization", "Corporation", "LocalBusiness", "Store", "OnlineStore"}
_PAINT = {"background", "background-color", "color"}


def logo_urls(soup: BeautifulSoup, page_url: str) -> tuple[str, ...]:
    """Logo links from a marked header image, an organisation, or a logo-specific meta tag."""
    raw = [img.get("src") or img.get("data-src") for img in soup.select(_HEADER_LOGOS)]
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


def _nodes(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        for item in value:
            yield from _nodes(item)
    elif isinstance(value, dict):
        yield value
        graph = value.get("@graph")
        if isinstance(graph, list):
            yield from _nodes(graph)


def colours(soup: BeautifulSoup) -> list[str]:
    """Literal paint on the header or buttons, plus the declared theme colour."""
    found: dict[str, None] = {}
    for tag in soup.select('meta[name="theme-color"]'):
        content = tag.get("content")
        if isinstance(content, str) and (colour := _hex(content)) is not None:
            found[colour] = None
    for tag in soup.select('header[style], [role="banner"][style], button[style]'):
        for entry in parse_declaration_list(tag["style"], skip_whitespace=True, skip_comments=True):
            if entry.type != "declaration" or entry.lower_name not in _PAINT:
                continue
            tokens = [token for token in entry.value if token.type != "whitespace"]
            if len(tokens) == 1 and (colour := _hex(tokens[0])) is not None:
                found[colour] = None
    return list(found)[:3]


def _hex(value: Any) -> str | None:
    parsed = parse_color(value)
    if parsed is None or isinstance(parsed, str) or parsed.alpha != 1:
        return None
    return "#" + "".join(
        f"{max(0, min(255, round(component * 255))):02x}" for component in parsed[:3]
    )
