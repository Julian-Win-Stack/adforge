"""What the robot does in a real browser (Playwright): keeps a chat open in one tab, and in
another opens a shared video's page, watches it to its end and opens it again."""

import time
from pathlib import Path
from threading import Event
from typing import Any

from machine import Machine, proxy_for
from parts import Stopping
from playwright.sync_api import (
    Browser,
    Error,
    Page,
    Playwright,
    Request,
    Response,
    Route,
    sync_playwright,
)
from record import LONGEST_STALL_SECONDS, SLOWEST_SECONDS, Record, why_failed

LOOK_EVERY_MS = 500
OPEN_AGAIN_MS = 2000
OPEN_TIMEOUT_MS = 120_000
# How long a chat tab that reloaded itself has to ask for its chat's news again.
CHAT_BACK_SECONDS = 10.0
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
# The viewer id a shared page sends, kept where the page keeps it (frontend/src/pageSeen.ts). The
# app knows it as the robot's and counts no open of it (backend/activity/staff_looks.py).
ROBOT_VIEWER = "deploy-check-robot"
_IS_THE_ROBOT = f"""(() => {{
  try {{ localStorage.setItem("adforge.watcher", "{ROBOT_VIEWER}"); }} catch {{}}
}})()"""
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
        # Its page is gone for good, so a new tab has to take its place.
        self.lost = False
        # When it reloaded itself, as an open tab does for a new version, until its chat is back.
        self.reloaded_at: float | None = None
        # What a page showing this tab's chat keeps asking for, and whether this page has.
        self.news = f"{machine.address}/api/sessions/{path.rsplit('/', 1)[-1]}/messages/"
        self.asked_for_news = False
        self.open_requests: dict[Request, float] = {}
        # What those whose answer has begun were answered with.
        self.statuses: dict[Request, int] = {}
        # Only the chat needs a sign-in; a shared video's viewer has none.
        headers = {"Authorization": f"Bearer {machine.key}"} if part == "chat tab" else {}
        self.context = browser.new_context(extra_http_headers=headers)
        self.context.add_init_script(_ONLY_READS)
        self.context.add_init_script(_IS_THE_ROBOT)
        self.context.route("**/*", self._only_reads)
        self.page: Page = self.context.new_page()
        self.page.on("request", self._asked)
        self.page.on("response", self._answered)
        self.page.on("requestfinished", self._finished)
        self.page.on("requestfailed", self._dropped)
        self.page.on("crash", self._crashed)
        self.page.on("console", self._console)
        self.page.on("pageerror", lambda error: record.note("console", part, str(error)[:300]))
        self.page.on("framenavigated", self._began)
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
        if request.url.startswith(self.news):
            self.asked_for_news = True
        if self._ours(request):
            self.open_requests[request] = time.monotonic()

    def _answered(self, response: Response) -> None:
        """A bad status is kept as it comes: a player may drop the request right after it."""
        if response.status >= 400:
            began = self.open_requests.pop(response.request, None)
            if began is not None:
                self._keep(response.request, response.status, time.monotonic() - began)
        elif response.request in self.open_requests:
            self.statuses[response.request] = response.status

    def _finished(self, request: Request) -> None:
        began = self.open_requests.pop(request, None)
        self.statuses.pop(request, None)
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
        status = self.statuses.pop(request, None)
        if began is None:
            return
        waited = time.monotonic() - began
        if request.failure != DROPPED:
            self._keep(request, None, waited, f"no answer ({request.failure})")
        elif waited > SLOWEST_SECONDS and request.resource_type != "media":
            # An answer the page dropped before its end did come: it "took" that long.
            error = "" if status else f"no answer in {waited:.0f} s, then dropped"
            self._keep(request, status, waited, error)

    def _keep(self, request: Request, status: int | None, seconds: float, error: str = "") -> None:
        why = why_failed(status, seconds, error, expected=range(200, 400))
        path = request.url.removeprefix(self.machine.address)
        self.record.request(self.part, request.method, path, status, seconds, why)

    def _crashed(self, _: Page) -> None:
        self.lost = True
        self.record.failed(self.part, "the tab crashed")

    def _console(self, message: Any) -> None:
        if message.type == "error":
            self.record.note("console", self.part, message.text[:300])

    def _began(self, _: Any) -> None:
        # The page before it asks for news until this moment.
        self.asked_for_news = False

    def _loaded(self, _: Page) -> None:
        # A reload that failed shows the browser's own error page, at another address.
        ours = self.page.url.startswith(self.machine.address)
        if self.part == "chat tab" and ours and not self.opening:
            self.reloaded_at = time.monotonic()
            self.record.note("tab_reloaded", self.part, "the tab reloaded itself")

    def open(self) -> None:
        self.opening, self.reloaded_at = True, None
        try:
            self.page.goto(self.address, wait_until="domcontentloaded", timeout=OPEN_TIMEOUT_MS)
        except Error:
            # Its request is recorded as failed. Asking such a page anything can wait forever.
            self.lost = True
        self.opening = False

    def is_open(self) -> bool:
        """Whether the app's page is in the tab, not the browser's own error page."""
        if self.lost:
            return False
        try:
            return bool(self.page.evaluate("Boolean(document.querySelector('#root'))"))
        except Error:
            # Asked in the middle of a reload, or of a crash that `_crashed` hears of.
            return not self.lost

    def lost_its_chat(self) -> bool:
        """Whether the tab reloaded itself and didn't open its chat again, which is recorded."""
        if self.reloaded_at is None:
            return False
        if self.asked_for_news:
            self.reloaded_at = None
        elif time.monotonic() - self.reloaded_at > CHAT_BACK_SECONDS:
            self.reloaded_at = None
            self.record.failed(self.part, "came back without the chat it had open")
            return True
        return False

    def wait_for_its_chat(self, cut_off: Event) -> None:
        """A tab that reloaded itself just before the robot stops has its time all the same."""
        while self.reloaded_at is not None and self.is_open() and not cut_off.is_set():
            if not self.lost_its_chat():
                self.page.wait_for_timeout(LOOK_EVERY_MS)

    def look_for_stuck_requests(self, longest: float = OPEN_TIMEOUT_MS / 1000) -> None:
        """A request with no end at all would never be recorded."""
        for request, began in list(self.open_requests.items()):
            waited = time.monotonic() - began
            if waited > longest and request.resource_type != "media":
                del self.open_requests[request]
                self._keep(request, None, waited, f"no answer in {waited:.0f} s")

    def close(self) -> None:
        self.look_for_stuck_requests(SLOWEST_SECONDS)
        self.context.close()


class Watching:
    """Whether the video in a tab moves on."""

    def __init__(self) -> None:
        self.at = -1.0
        self.moved = time.monotonic()
        self.told = False

    def is_over(self, tab: Tab) -> bool:
        """Whether a new viewer should come: the video ended, or stands still with nothing
        more on its way (the page's own error message, say, which never tries again). A stop
        past LONGEST_STALL_SECONDS is recorded once."""
        if tab.lost:
            return True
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
        stood = now - self.moved
        return self.told and (not tab.open_requests or stood > OPEN_TIMEOUT_MS / 1000)


def browse(
    machine: Machine, record: Record, chat_id: str, link_code: str, stopping: Stopping
) -> None:
    with sync_playwright() as playwright:
        browser = launch(playwright, machine)

        # Every wait is this empty page's: while Playwright waits, the tabs' requests go on.
        clock = browser.new_page()

        def opened(part: str, path: str) -> Tab:
            tab = Tab(browser, machine, record, part, path)
            tab.open()
            return tab

        chat = opened("chat tab", f"/chats/{chat_id}")
        while not stopping.soon.is_set():
            # A new browser store each time: the page plays a video it has saved from the browser's
            # own store, with no request at all.
            shared = opened("video tab", f"/watch/{link_code}")
            watching = Watching()
            while not stopping.soon.is_set() and shared.is_open() and not watching.is_over(shared):
                chat.look_for_stuck_requests()
                shared.look_for_stuck_requests()
                if not chat.is_open():
                    chat.close()
                    clock.wait_for_timeout(OPEN_AGAIN_MS)
                    chat = opened("chat tab", f"/chats/{chat_id}")
                elif chat.lost_its_chat():
                    # On the start page nothing would be asked about the chat.
                    clock.wait_for_timeout(OPEN_AGAIN_MS)
                    chat.open()
                clock.wait_for_timeout(LOOK_EVERY_MS)
            if not shared.is_open():
                clock.wait_for_timeout(OPEN_AGAIN_MS)
            shared.close()
        chat.wait_for_its_chat(stopping.now)
        chat.close()
        browser.close()


def launch(playwright: Playwright, machine: Machine) -> Browser:
    proxy = proxy_for(machine.address)
    return playwright.chromium.launch(
        executable_path=CLOUD_BROWSER if Path(CLOUD_BROWSER).exists() else None,
        args=["--autoplay-policy=no-user-gesture-required"],
        proxy={"server": proxy} if proxy else None,
        # Ctrl-C in a terminal reaches the browser too: the robot closes it, once it is done.
        handle_sigint=False,
        handle_sigterm=False,
    )
