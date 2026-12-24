"""What the robot does in a real browser (Playwright): keeps a chat open in one tab, and in
another opens a shared video's page, watches it to its end and opens it again."""

import os
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from machine import Machine
from parts import Stopping
from playwright.sync_api import Browser, Error, Page, Playwright, Request, Route, sync_playwright
from record import LONGEST_STALL_SECONDS, Record, why_failed

LOOK_EVERY_MS = 500
OPEN_AGAIN_MS = 2000
OPEN_TIMEOUT_MS = 60_000
# Where a Claude cloud container keeps its browser; elsewhere Playwright finds its own.
CLOUD_BROWSER = "/opt/pw-browsers/chromium"
# What the browser itself says of a request it dropped, as when a tab reloads or a player
# has enough of a video.
DROPPED = "net::ERR_ABORTED"
# Playwright never sees a call a page makes while it closes (`keepalive`), and a shared page
# reports its play right then. So the page's own ways to send are taken from it first.
_ONLY_READS = """(() => {
  const read = window.fetch.bind(window);
  window.fetch = (asked, how) => {
    const method = String(how?.method ?? asked?.method ?? "GET").toUpperCase();
    if (method === "GET" || method === "HEAD") return read(asked, how);
    return Promise.resolve(new Response(null, { status: 204 }));
  };
  navigator.sendBeacon = () => true;
})()"""
_WHERE_THE_VIDEO_IS = """() => {
  const video = document.querySelector("video");
  if (!video) return null;
  if (video.paused && !video.ended) { video.muted = true; video.play().catch(() => {}); }
  return { at: video.currentTime, ended: video.ended };
}"""


class Tab:
    """One open page whose requests are recorded as `part`'s."""

    def __init__(self, browser: Browser, machine: Machine, record: Record, part: str, path: str):
        self.machine = machine
        self.record = record
        self.part = part
        self.address = machine.address + path
        self.opening = True
        self.open_requests: dict[Request, float] = {}
        # Only the chat needs a sign-in; a shared video's viewer has none.
        headers = {"Authorization": f"Bearer {machine.key}"} if part == "chat tab" else {}
        self.context = browser.new_context(extra_http_headers=headers)
        self.context.add_init_script(_ONLY_READS)
        self.context.route("**/*", self._only_reads)
        self.page: Page = self.context.new_page()
        self.page.on("request", self._asked)
        self.page.on("requestfinished", self._finished)
        self.page.on("requestfailed", self._dropped)
        self.page.on("console", self._console)
        self.page.on("pageerror", lambda error: record.note("console", part, str(error)[:300]))
        self.page.on("domcontentloaded", self._loaded)

    def _only_reads(self, route: Route) -> None:
        """No call of the page that isn't a read leaves the browser: a shared page's report of
        a play would email staff (backend/activity/watch_mail.py). Nor does one to another
        address, which would carry the machine key there. `_ONLY_READS` stops what this can't."""
        request = route.request
        if not request.url.startswith(self.machine.address + "/"):
            route.abort()
        elif request.method not in ("GET", "HEAD"):
            route.fulfill(status=204)
        else:
            route.continue_()

    def _ours(self, request: Request) -> bool:
        return request.method in ("GET", "HEAD") and request.url.startswith(
            self.machine.address + "/"
        )

    def _asked(self, request: Request) -> None:
        if self._ours(request):
            self.open_requests[request] = time.monotonic()

    def _finished(self, request: Request) -> None:
        began = self.open_requests.pop(request, None)
        if began is None:
            return
        response = request.response()
        timing = request.timing
        # A player leaves a video's request open while it has enough, so only the wait for its
        # first byte counts; a video that stands still is seen by watching it.
        ended = timing["responseStart" if request.resource_type == "media" else "responseEnd"]
        seconds = max(0.0, ended) / 1000
        self._keep(request, response.status if response else None, seconds)

    def _dropped(self, request: Request) -> None:
        began = self.open_requests.pop(request, None)
        if began is None or request.failure == DROPPED:
            return
        self._keep(request, None, time.monotonic() - began, f"no answer ({request.failure})")

    def _keep(self, request: Request, status: int | None, seconds: float, error: str = "") -> None:
        why = why_failed(status, seconds, error, expected=range(200, 400))
        path = request.url.removeprefix(self.machine.address)
        self.record.request(self.part, request.method, path, status, seconds, why)

    def _console(self, message: Any) -> None:
        if message.type == "error":
            self.record.note("console", self.part, message.text[:300])

    def _loaded(self, _: Page) -> None:
        # A reload that failed shows the browser's own error page, at another address.
        ours = self.page.url.startswith(self.machine.address)
        if self.part == "chat tab" and ours and not self.opening:
            self.record.note("tab_reloaded", self.part, "the tab reloaded itself")

    def open(self) -> None:
        self.opening = True
        try:
            self.page.goto(self.address, wait_until="domcontentloaded", timeout=OPEN_TIMEOUT_MS)
        except Error:
            # Its request is recorded as failed; `is_open` finds no page and it is opened again.
            pass
        self.opening = False

    def is_open(self) -> bool:
        """Whether the app's page is in the tab, not the browser's own error page."""
        try:
            return bool(self.page.evaluate("Boolean(document.querySelector('#root'))"))
        except Error:
            # Asked in the middle of a reload.
            return True

    def look_for_stuck_requests(self) -> None:
        """A request with no end at all would never be recorded."""
        for request, began in list(self.open_requests.items()):
            waited = time.monotonic() - began
            if waited > OPEN_TIMEOUT_MS / 1000 and request.resource_type != "media":
                del self.open_requests[request]
                self._keep(request, None, waited, f"no answer in {waited:.0f} s")

    def close(self) -> None:
        self.context.close()


class Watching:
    """Whether the video in a tab moves on."""

    def __init__(self) -> None:
        self.at = -1.0
        self.moved = time.monotonic()
        self.told = False

    def look(self, tab: Tab) -> bool:
        """Whether it ended. A stop past LONGEST_STALL_SECONDS is recorded once."""
        try:
            seen = tab.page.evaluate(_WHERE_THE_VIDEO_IS)
        except Error:
            seen = None
        if seen and seen["ended"]:
            return True
        now = time.monotonic()
        if seen and seen["at"] > max(self.at, 0.0):
            self.at, self.moved, self.told = seen["at"], now, False
        elif now - self.moved > LONGEST_STALL_SECONDS and not self.told:
            self.told = True
            where = f"at {self.at:.1f} s" if self.at > 0 else "before it began"
            tab.record.failed(
                tab.part, f"the video stood still for over {LONGEST_STALL_SECONDS:g} s, {where}"
            )
        return False


def browse(
    machine: Machine, record: Record, chat_id: str, link_code: str, stopping: Stopping
) -> None:
    with sync_playwright() as playwright:
        browser = launch(playwright, machine)
        chat = Tab(browser, machine, record, "chat tab", f"/chats/{chat_id}")
        chat.open()
        while not stopping.soon.is_set():
            # A new viewer each time: the page plays a video it has saved from the browser's
            # own store, with no request at all.
            shared = Tab(browser, machine, record, "video tab", f"/watch/{link_code}")
            shared.open()
            watching = Watching()
            while not stopping.soon.is_set() and not watching.look(shared):
                chat.look_for_stuck_requests()
                shared.look_for_stuck_requests()
                for tab in (chat, shared):
                    if not tab.is_open():
                        tab.page.wait_for_timeout(OPEN_AGAIN_MS)
                        tab.open()
                shared.page.wait_for_timeout(LOOK_EVERY_MS)
            shared.close()
        chat.close()
        browser.close()


def launch(playwright: Playwright, machine: Machine) -> Browser:
    return playwright.chromium.launch(
        executable_path=CLOUD_BROWSER if Path(CLOUD_BROWSER).exists() else None,
        args=["--autoplay-policy=no-user-gesture-required"],
        proxy=_proxy(machine),
    )


def _proxy(machine: Machine) -> Any:
    proxy = urllib.request.getproxies().get("https")
    host = urlsplit(machine.address).hostname or ""
    if not proxy or urllib.request.proxy_bypass(host):
        return None
    return {"server": proxy, "bypass": os.environ.get("NO_PROXY", "")}
