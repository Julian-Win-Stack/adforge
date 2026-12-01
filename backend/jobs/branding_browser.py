"""Draw a logo or read authored paint without loading the shop's outside resources."""

import asyncio
from base64 import b64encode
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from bs4 import BeautifulSoup
from playwright.async_api import Page, async_playwright

from . import page_browser

_CSP = (
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
    "img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">"
)
_PAINT_TARGETS = 'header, [role="banner"], button, [role="button"], input[type="submit"]'
_PAINT = """
selector => {
    const elements = [...document.querySelectorAll(selector)];
    const measure = node => {
        const style = getComputedStyle(node);
        const visible = node.getClientRects().length > 0 && style.visibility === 'visible';
        return {
            background: style.backgroundImage === 'none' ? style.backgroundColor : null,
            foreground: node.textContent.trim() || node.value ? style.color : null,
            visible,
        };
    };
    const authored = elements.map(measure);
    for (const sheet of document.styleSheets) sheet.disabled = true;
    for (const node of document.querySelectorAll('[style]')) node.removeAttribute('style');
    const original = elements.map(measure);
    return authored.flatMap(({background, foreground, visible}, index) => visible ? [
        background !== original[index].background ? background : null,
        foreground !== original[index].foreground ? foreground : null,
    ].filter(Boolean) : []);
}
"""


@asynccontextmanager
async def _offline_page() -> AsyncIterator[Page]:
    async with asyncio.timeout(15), async_playwright() as playwright:
        browser = await page_browser.launch(playwright, timeout=10)
        try:
            context = await browser.new_context(
                offline=True,
                service_workers="block",
                accept_downloads=False,
                java_script_enabled=False,
            )
            await context.route("**/*", lambda route: route.abort())
            yield await context.new_page()
        finally:
            await browser.close()


async def svg_picture(content: bytes) -> bytes:
    source = b64encode(content).decode("ascii")
    async with _offline_page() as tab:
        await tab.set_content(
            f"{_CSP}"
            "<style>body{margin:0} img{display:block;max-width:640px;max-height:640px}</style>"
            f'<img src="data:image/svg+xml;base64,{source}">'
        )
        return await tab.locator("img").screenshot(omit_background=True)


async def applied_paint(soup: BeautifulSoup) -> list[str]:
    targets = soup.select(_PAINT_TARGETS)
    if not targets or (soup.style is None and soup.select_one("[style]") is None):
        return []
    for tag in soup.select("script, iframe, object, embed, link, meta[http-equiv], base"):
        tag.decompose()
    async with _offline_page() as tab:
        await tab.set_content(f"{_CSP}{soup}", wait_until="domcontentloaded")
        return cast(list[str], await tab.evaluate(_PAINT, _PAINT_TARGETS))
