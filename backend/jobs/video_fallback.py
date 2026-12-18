"""The outside download service for a page video our own download couldn't fetch (spec #1806
Piece 2). Only YouTube is tried: YouTube refuses cloud machines (docs/limitations.md), and no
outside service was tested for other sites. Two Apify actors, with the token in APIFY_TOKEN
(empty: the fallback is off and the video is kept as its link, as before):

1. Length first (`streamers/youtube-scraper`, about $0.003 a video): a video over
   WATCH_PAGE_VIDEO_MOST_SECONDS is never downloaded, as the downloader has no length limit.
2. Download (`streamers/youtube-video-downloader`, about 5 cents a minute at 720p).

Downloads cost at most MOST_DOLLARS_PER_PAGE per product page, counted from each video's
length before it is asked for. No job or notice here: the caller tells why a video was left
out from NotFetched."""

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

APIFY_RUNS = "https://api.apify.com/v2/acts/{actor}/runs"
APIFY_RUN = "https://api.apify.com/v2/actor-runs/{run}"
APIFY_ITEMS = "https://api.apify.com/v2/datasets/{dataset}/items"
LENGTH_ACTOR = "streamers~youtube-scraper"
DOWNLOAD_ACTOR = "streamers~youtube-video-downloader"
# What the length lookup may cost at most (it costs about $0.003).
LENGTH_MOST_DOLLARS = 0.05
# The downloader's price: $0.005 a MB, about 5 cents a minute at 720p (tested Dec 8 2026:
# 98 s came as 16.6 MB for $0.08).
DOLLARS_PER_MINUTE = 0.05
# The most the downloads of one product page may cost together (Claude's number, told to
# Julian, spec #1806).
MOST_DOLLARS_PER_PAGE = 2.0
# An actor run that hasn't finished in this long is given up on.
MOST_RUN_SECONDS = 900
# Each wait for a run asks Apify to hold the answer this long (its longest is 60 s).
WAIT_SECONDS = 60
# The downloaded file is fetched with this read timeout, and no bigger than this.
FILE_TIMEOUT_SECONDS = 120
MOST_FILE_BYTES = 2_000_000_000
_DONE = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
_YOUTUBE = re.compile(
    r"(?:youtube(?:-nocookie)?\.com/(?:embed/|shorts/|watch\?(?:.*&)?v=)|youtu\.be/)"
    r"([A-Za-z0-9_-]{6,})"
)


class NotFetched(Exception):
    """The fallback was tried and gave no file. `failure` is false when it was left out on
    purpose (too long, over the page's money limit), true when the service failed."""

    def __init__(self, reason: str, *, failure: bool) -> None:
        super().__init__(reason)
        self.failure = failure


class _Purse:
    """The download money already promised for one product page."""

    def __init__(self) -> None:
        self.spent = 0.0

    def take(self, dollars: float) -> bool:
        if self.spent + dollars > MOST_DOLLARS_PER_PAGE:
            return False
        self.spent += dollars
        return True


_purses: dict[UUID | int | str, _Purse] = {}
_purses_lock = threading.Lock()


def is_on() -> bool:
    return bool(getattr(settings, "APIFY_TOKEN", ""))


def youtube_watch_url(src: str) -> str | None:
    """The watch link of a YouTube player or link, or None when `src` isn't YouTube."""
    found = _YOUTUBE.search(src)
    return f"https://www.youtube.com/watch?v={found.group(1)}" if found else None


def fetch(src: str, page_url: str, folder: Path, *, page: UUID | int | str = "") -> Path | None:
    """The page video at `src` downloaded through the outside service into `folder`, as an
    mp4. None when the fallback doesn't apply: it is off, or `src` isn't YouTube. Raises
    NotFetched when it was tried and gave no file. `page` names the product page whose money
    limit the download counts against. `page_url` is unused: the service fetches YouTube
    itself."""
    del page_url
    url = youtube_watch_url(src)
    if url is None or not is_on():
        return None
    seconds = _length(url)
    most = settings.WATCH_PAGE_VIDEO_MOST_SECONDS
    if seconds > most:
        raise NotFetched(
            f"it is {seconds:.0f} s long, over the {most} s the app watches, so it wasn't "
            "downloaded",
            failure=False,
        )
    dollars = round(max(seconds, 1) / 60 * DOLLARS_PER_MINUTE, 3)
    with _purses_lock:
        purse = _purses.setdefault(page, _Purse())
        taken = purse.take(dollars)
    if not taken:
        raise NotFetched(
            f"downloading it would cost about ${dollars:.2f}, past the ${MOST_DOLLARS_PER_PAGE:g} "
            "a product page may spend on downloads",
            failure=False,
        )
    try:
        return _download(url, folder, dollars)
    except Exception:
        with _purses_lock:
            purse.spent -= dollars
        raise


def _length(url: str) -> float:
    items = _run(LENGTH_ACTOR, {"startUrls": [{"url": url}], "maxResults": 1}, LENGTH_MOST_DOLLARS)
    duration = str((items[0] if items else {}).get("duration") or "")
    if not re.fullmatch(r"\d+(:\d+){0,2}", duration):
        raise NotFetched(f"the length lookup gave no length ({duration!r})", failure=True)
    seconds = 0.0
    for part in duration.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


def _download(url: str, folder: Path, dollars: float) -> Path:
    items = _run(
        DOWNLOAD_ACTOR,
        {
            "videos": [{"url": url}],
            "preferredQuality": "720p",
            "preferredFormat": "mp4",
            "storeInKVStore": True,
        },
        # A little room over the estimate: the price is by the MB, the estimate by the minute.
        round(dollars * 1.5 + 0.05, 2),
    )
    link = str((items[0] if items else {}).get("downloadedFileUrl") or "")
    if not link:
        raise NotFetched("the downloader gave back no file link", failure=True)
    file = folder / "video.mp4"
    got = 0
    headers = _auth() if link.startswith("https://api.apify.com/") else {}
    timeout = httpx.Timeout(FILE_TIMEOUT_SECONDS, connect=30)
    with httpx.stream("GET", link, headers=headers, timeout=timeout, follow_redirects=True) as r:
        if r.status_code != 200:
            raise NotFetched(f"its file answered {r.status_code}", failure=True)
        with file.open("wb") as out:
            for chunk in r.iter_bytes():
                got += len(chunk)
                if got > MOST_FILE_BYTES:
                    raise NotFetched("its file was too big to be a product video", failure=True)
                out.write(chunk)
    if not got:
        raise NotFetched("its file was empty", failure=True)
    return file


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.APIFY_TOKEN}"}


def _run(actor: str, given: dict[str, Any], most_dollars: float) -> list[dict[str, Any]]:
    """Run `actor` on `given`, paying at most `most_dollars`, and give back its items."""
    started = time.monotonic()
    try:
        with httpx.Client(headers=_auth(), timeout=WAIT_SECONDS + 30) as client:
            answer = client.post(
                APIFY_RUNS.format(actor=actor),
                params={"maxTotalChargeUsd": most_dollars, "waitForFinish": WAIT_SECONDS},
                json=given,
            )
            answer.raise_for_status()
            run = answer.json()["data"]
            while run.get("status") not in _DONE:
                if time.monotonic() - started > MOST_RUN_SECONDS:
                    client.post(f"{APIFY_RUN.format(run=run['id'])}/abort")
                    raise NotFetched(f"{actor} took over {MOST_RUN_SECONDS} s", failure=True)
                answer = client.get(
                    APIFY_RUN.format(run=run["id"]), params={"waitForFinish": WAIT_SECONDS}
                )
                answer.raise_for_status()
                run = answer.json()["data"]
            if run["status"] != "SUCCEEDED":
                raise NotFetched(f"{actor} ended {run['status']}", failure=True)
            answer = client.get(
                APIFY_ITEMS.format(dataset=run["defaultDatasetId"]), params={"clean": "true"}
            )
            answer.raise_for_status()
            items = answer.json()
    except httpx.HTTPError as error:
        raise NotFetched(f"{actor} couldn't be reached: {error}", failure=True) from error
    logger.info("Apify %s run took %.0f s", actor, time.monotonic() - started)
    return items if isinstance(items, list) else []
