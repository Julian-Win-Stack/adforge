"""The restricted Chromium launcher for rendering stored HTML or images."""

import os

from playwright.async_api import Browser, Playwright

_BROWSER_ENV = {"HOME", "LANG", "LC_ALL", "PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR"}


async def launch(playwright: Playwright, *, timeout: float) -> Browser:
    return await playwright.chromium.launch(
        args=["--host-resolver-rules=MAP * ~NOTFOUND", "--disable-gpu"],
        chromium_sandbox=True,
        executable_path=os.environ.get("WORDS_PAGE_CHROMIUM"),
        timeout=timeout * 1000,
        env={name: os.environ[name] for name in _BROWSER_ENV if name in os.environ},
    )
