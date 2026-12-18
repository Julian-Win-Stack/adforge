"""Fetch page videos from YouTube using Apify when the normal download gave no file."""

import re
import time
from hashlib import sha256
from math import ceil
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit
from uuid import UUID

import httpx
from django.conf import settings
from django.db.models import F

from adforge.retry import OutsideServiceDown
from jobs import page
from jobs.models import PageVideoDownloadBudget

API = "https://api.apify.com/v2"
LENGTH_ACTOR = "streamers~youtube-scraper"
DOWNLOAD_ACTOR = "streamers~youtube-video-downloader"
LENGTH_CAP_CENTS = 5
PAGE_DOWNLOAD_CAP_CENTS = 200
DOWNLOAD_CENTS_PER_MINUTE = 5
WAIT_SECONDS = 60
RUN_SECONDS = 900
FILE_SECONDS = 120
FILE_BYTES = 2_000_000_000
_FINAL_STATES = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_EMBED_HOSTS = {"youtube-nocookie.com", "www.youtube-nocookie.com"}


class NotFetched(Exception):
    def __init__(self, reason: str, *, failure: bool = True) -> None:
        super().__init__(reason)
        self.failure = failure


def watch_url(src: str) -> str | None:
    """Return the canonical watch URL when the player link belongs to YouTube."""
    try:
        url = urlsplit(src)
    except ValueError:
        return None
    if url.scheme not in {"http", "https"} or url.username is not None:
        return None
    parts = url.path.strip("/").split("/")
    video_id = ""
    if url.hostname in {"youtu.be", "www.youtu.be"} and len(parts) == 1:
        video_id = parts[0]
    elif url.hostname in _YOUTUBE_HOSTS and parts == ["watch"]:
        video_id = parse_qs(url.query).get("v", [""])[0]
    elif len(parts) == 2 and (
        (url.hostname in _YOUTUBE_HOSTS and parts[0] in {"embed", "shorts"})
        or (url.hostname in _EMBED_HOSTS and parts[0] == "embed")
    ):
        video_id = parts[1]
    if re.fullmatch(r"[A-Za-z0-9_-]{6,}", video_id):
        return f"https://www.youtube.com/watch?v={video_id}"
    return None


def fetch(url: str, folder: Path, *, product_id: UUID, page_url: str) -> Path:
    """Download a canonical YouTube URL at 720p, or report why it was left as a link."""
    with httpx.Client(
        headers={"Authorization": f"Bearer {settings.APIFY_TOKEN}"},
        timeout=WAIT_SECONDS + 30,
    ) as client:
        seconds = _length(client, url)
        # Until page and owner watcher limits are separate, use the one both share.
        most = getattr(settings, "WATCH_PAGE_VIDEO_MOST_SECONDS", settings.WATCH_VIDEO_MOST_SECONDS)
        if seconds > most:
            raise NotFetched(
                f"it is {seconds} s long, over the {most} s the app watches", failure=False
            )
        # The price is per MB. Allow some room over the duration estimate, but reserve the
        # actual cap we're sending to Apify. A failed request may still have run and billed.
        cap = ceil(seconds * DOWNLOAD_CENTS_PER_MINUTE * 1.5 / 60) + 5
        if not _reserve(product_id, page_url, cap):
            raise NotFetched(
                f"its ${cap / 100:.2f} download cap would exceed the $2 page allowance",
                failure=False,
            )
        result = _run(
            client,
            DOWNLOAD_ACTOR,
            {
                "videos": [{"url": url}],
                "preferredQuality": "720p",
                "preferredFormat": "mp4",
                "storeInKVStore": True,
            },
            cap,
        )
        link = result.get("downloadedFileUrl")
        if not isinstance(link, str) or not link:
            raise NotFetched("the downloader gave back no file link")
        return _fetch_file(client, link, folder / "video.mp4")


def _reserve(product_id: UUID, page_url: str, cents: int) -> bool:
    # The accepted page's final URL is stable through watch retries. A fragment doesn't
    # change the downloaded page. A replacement link can reuse a Product, so keep both caps.
    page_key = sha256(urlsplit(page_url)._replace(fragment="").geturl().encode()).hexdigest()
    budget, _ = PageVideoDownloadBudget.objects.get_or_create(
        product_id=product_id, page_key=page_key
    )
    return bool(
        PageVideoDownloadBudget.objects.filter(
            pk=budget.pk, reserved_cents__lte=PAGE_DOWNLOAD_CAP_CENTS - cents
        ).update(reserved_cents=F("reserved_cents") + cents)
    )


def _length(client: httpx.Client, url: str) -> int:
    result = _run(
        client, LENGTH_ACTOR, {"startUrls": [{"url": url}], "maxResults": 1}, LENGTH_CAP_CENTS
    )
    duration = str(result.get("duration") or "")
    if not re.fullmatch(r"\d{1,5}(?::[0-5]?\d){0,2}", duration, flags=re.ASCII):
        raise NotFetched("the length lookup gave no usable duration")
    seconds = 0
    for part in duration.split(":"):
        seconds = seconds * 60 + int(part)
    if not seconds:
        raise NotFetched("the length lookup gave no usable duration")
    return seconds


def _run(client: httpx.Client, actor: str, given: dict[str, Any], cap_cents: int) -> dict[str, Any]:
    started = time.monotonic()
    try:
        response = client.post(
            f"{API}/acts/{actor}/runs",
            params={"waitForFinish": WAIT_SECONDS, "maxTotalChargeUsd": f"{cap_cents / 100:.2f}"},
            json=given,
        )
        response.raise_for_status()
        run = response.json()["data"]
        while run["status"] not in _FINAL_STATES:
            run_url = f"{API}/actor-runs/{run['id']}"
            if time.monotonic() - started >= RUN_SECONDS:
                client.post(f"{run_url}/abort")
                raise NotFetched(f"{actor} took over {RUN_SECONDS} s")
            response = client.get(run_url, params={"waitForFinish": WAIT_SECONDS})
            response.raise_for_status()
            run = response.json()["data"]
        if run["status"] != "SUCCEEDED":
            raise NotFetched(f"{actor} did not complete successfully")
        response = client.get(
            f"{API}/datasets/{run['defaultDatasetId']}/items", params={"clean": "true"}
        )
        response.raise_for_status()
        items = response.json()
    except httpx.HTTPStatusError as error:
        raise NotFetched(f"{actor} answered HTTP {error.response.status_code}") from error
    except httpx.HTTPError as error:
        raise NotFetched(f"{actor} could not be reached") from error
    except (KeyError, TypeError, ValueError) as error:
        raise NotFetched(f"{actor} gave an unreadable answer") from error
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0]
    return {}


def _fetch_file(client: httpx.Client, link: str, target: Path) -> Path:
    try:
        url = urlsplit(link)
        if url.scheme != "https" or url.username is not None:
            raise NotFetched("the downloader gave an invalid file link")
        public_link = (
            _fetch_apify_record(client, link, target)
            if url.netloc == "api.apify.com" and url.path.startswith("/v2/key-value-stores/")
            else link
        )
        if public_link is not None:
            # Public files and redirected storage records use the page media address checks.
            page.download_to(
                public_link, target, max_bytes=FILE_BYTES, most_seconds=FILE_SECONDS, what="video"
            )
    except (httpx.HTTPError, OutsideServiceDown, page.PageUnreadable, ValueError) as error:
        raise NotFetched("the downloader's file could not be read") from error
    if not target.stat().st_size:
        raise NotFetched("the downloader's file was empty")
    return target


def _fetch_apify_record(client: httpx.Client, link: str, target: Path) -> str | None:
    """Save the authenticated storage record, or return its redirect for a public fetch."""
    fetched = 0
    started = time.monotonic()
    with client.stream("GET", link, timeout=FILE_SECONDS) as response:
        if response.has_redirect_location:
            return urljoin(link, response.headers["location"])
        if response.status_code != httpx.codes.OK:
            raise NotFetched(f"the downloader's file answered HTTP {response.status_code}")
        with target.open("wb") as out:
            for chunk in response.iter_bytes():
                fetched += len(chunk)
                if fetched > FILE_BYTES or time.monotonic() - started > FILE_SECONDS:
                    raise NotFetched("the file exceeded the download size or time limit")
                out.write(chunk)
    return None
