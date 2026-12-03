"""Read product pages for advice without starting an ad or changing the chat's Product."""

import contextvars
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from django.conf import settings
from django.db import connection, transaction
from pydantic import Field

from adforge import file_store, monitoring
from adforge.retry import OutsideServiceDown, with_retries
from chat.models import Session
from gateway.types import Image
from jobs import firecrawl, notices, page, page_source, page_text, picker_grids, step_lines
from jobs.models import Product

from .loop import Refused, Tool, ToolResult
from .models import COMPARE_PRODUCT_PAGES, ToolCall

logger = logging.getLogger(__name__)

MOST_LINKS = 5
MOST_PHOTOS_PER_LINK = 8


class _ReadInterrupted(Exception):
    """This comparison requested the page before the worker stopped and has no reply."""


class CompareProductPages(Tool):
    """Compare two to five product links from the owner. Get their page text, buying facts
    and numbered photo sheets. Only read for comparison. When the owner chooses a product,
    use read_page to start its normal page read.
    """

    name = COMPARE_PRODUCT_PAGES
    links: list[str] = Field(description="All the product-page links the owner sent to compare.")

    def run(self, call: ToolCall) -> ToolResult:
        count = len(self.links)
        if count < 2:
            raise Refused("comparison needs at least two links. Use read_page for a single link.")
        if count > MOST_LINKS:
            raise Refused(
                f"comparison takes up to {MOST_LINKS} links, and you gave {count}. "
                f"Ask the shop owner which {MOST_LINKS} or fewer to compare."
            )
        if not settings.FIRECRAWL_API_KEY and page_source.current_source() is None:
            raise Refused("the page reader is unavailable, so those links can't be compared.")

        with (
            step_lines.showing(call.session, step_lines.COMPARING_PRODUCT_PAGES),
            ThreadPoolExecutor(max_workers=count) as pool,
        ):
            pending = [
                pool.submit(contextvars.copy_context().run, _compare, call, number, link)
                for number, link in enumerate(self.links, 1)
            ]
            results = [read.result() for read in pending]

        text = "\n\n".join(result.text for result in results)
        if call.session.one_agent:
            text += "\n\nTell the owner which links could not be read and why."
            if Product.objects.filter(session=call.session).exclude(page_html_key="").exists():
                text += (
                    " Use the comparison to answer their question. Keep this chat's ads on "
                    "the product whose page you already read."
                )
            else:
                text += (
                    " If all links failed, ask for working links. Otherwise pick a product from "
                    "what you could read using the prices, offers, stock, reviews and photos. "
                    "If the owner asked you to choose, say your pick and why in a short reply and "
                    "call read_page for that link in the same turn. Keep any questions for the "
                    "Ideas card. Otherwise mark your pick, recommend a colour or version, "
                    "describe three directions for the ad and why they fit, and ask which product "
                    "to use. Wait for their choice before reading the page for their ad."
                )
        return ToolResult(text, [photo for result in results for photo in result.pictures])


class OneAgentCompareProductPages(CompareProductPages):
    """Compare two to five links from the owner, with page text, buying facts and photo sheets.
    When a product is already in use for the ad, answer the comparison question with these
    facts. A comparison never replaces the product already read for the ad."""


def _compare(call: ToolCall, number: int, link: str) -> ToolResult:
    """Read one link and keep a failed read in order alongside the other answers."""
    try:
        return _read(call, number, link)
    except (
        firecrawl.FirecrawlFailed,
        OutsideServiceDown,
        page.PageUnreadable,
        ValueError,
        _ReadInterrupted,
    ) as error:
        kind = (
            notices.COMPARISON_PAGE_READ_INTERRUPTED
            if isinstance(error, _ReadInterrupted)
            else notices.COMPARISON_PAGE_UNREADABLE
        )
        _report(call, kind, f"Page {number} {link}: {error}")
        return ToolResult(f"Page {number}: {link}\nCould not read this page: {error}", [])
    finally:
        connection.close()


def _read(call: ToolCall, number: int, link: str) -> ToolResult:
    page.product_link(link)
    with_retries(lambda: page.check_where_it_points(link))
    download = firecrawl.as_download(_page_answer(call, number, link), link)
    parsed = page.parse(download, only_page_product=True)
    if not any(text.strip() for text in (download.markdown or "", parsed.words, parsed.declared)):
        raise page.PageUnreadable("the page did not return any product text.")

    filtered = page_text.filter_page(download, parsed, check_readability=True)
    if filtered.unreadable_reason:
        raise page.PageUnreadable(filtered.unreadable_reason)
    if filtered.fallback:
        _report(call, notices.PAGE_TEXT_FILTER_FAILED, f"Page {number} {link}: {filtered.fallback}")
    if filtered.review_limit_notice:
        logger.info("Comparison %s, page %s: %s", call.pk, number, filtered.review_limit_notice)

    sheets = _photo_sheets(call, number, link, parsed.photo_urls)
    text = [
        f"Page {number}: {link}",
        f"Product: {parsed.name or '(name unavailable)'}",
        "Page text:",
        page.for_model(filtered.text) or "(no text)",
    ]
    facts = filtered.selling_facts
    if stock := facts.get("stock"):
        text += ["Stock:", *stock]
    if rating := facts.get("rating"):
        text += [f"Rating: {rating}"]
    if filtered.reviews:
        text += ["Reviews and shopper Q&A:", *filtered.reviews]
    text += [f"Photo sheets: {len(sheets)}." if sheets else "No declared photos could be shown."]
    return ToolResult("\n".join(text), sheets)


def _page_answer(call: ToolCall, number: int, link: str) -> dict[str, Any]:
    """Keep the request before it can bill and the answer as soon as it arrives."""
    prefix = _page_path(call, number)
    with transaction.atomic():
        ToolCall.objects.select_for_update().get(pk=call.pk)
        answer = _saved_json(f"{prefix}.json")
        if answer is not None:
            return answer
        failure = _saved_json(f"{prefix}-failed.json")
        if failure is not None:
            if failure["unreadable"]:
                raise page.PageUnreadable(failure["reason"])
            raise firecrawl.FirecrawlFailed(failure["reason"])
        if file_store.exists(f"{prefix}-requested"):
            raise _ReadInterrupted(
                "The page request was interrupted before its answer was saved. "
                "A new comparison can try this link again."
            )
        file_store.save(f"{prefix}-requested", b"requested")

    source = page_source.current_source() or firecrawl
    try:
        answer = source.read_page(link)
    except (page.PageUnreadable, firecrawl.FirecrawlFailed, OutsideServiceDown) as error:
        # Even an unreadable shop response can cost a Firecrawl credit.
        failure = {"unreadable": isinstance(error, page.PageUnreadable), "reason": str(error)}
        file_store.save(f"{prefix}-failed.json", json.dumps(failure).encode())
        raise
    file_store.save(f"{prefix}.json", json.dumps(answer, ensure_ascii=False).encode())
    return answer


def _page_path(call: ToolCall, number: int) -> str:
    return f"sessions/{call.session_id}/comparisons/{call.pk}/page-{number}"


def _saved_json(key: str) -> dict[str, Any] | None:
    if not file_store.exists(key):
        return None
    try:
        value = json.loads(file_store.read(key))
    except ValueError:
        # The worker may have stopped while writing the response.
        return None
    return value if isinstance(value, dict) else None


def kept_page(session: Session, link: str) -> str | None:
    """Find the raw Firecrawl answer for this exact URL from a completed comparison."""
    comparisons = session.tool_calls.filter(
        tool=COMPARE_PRODUCT_PAGES, answer="made", arguments__links__contains=[link]
    ).order_by("-pk")
    for compared in comparisons:
        links: list[str] = compared.arguments["links"]
        for number, chosen in enumerate(links, 1):
            key = f"{_page_path(compared, number)}.json"
            if chosen == link and _saved_json(key) is not None:
                return key
    return None


def _photo_sheets(call: ToolCall, number: int, link: str, photo_urls: list[str]) -> list[Image]:
    tiles = []
    skipped = []
    for position, url in enumerate(photo_urls[:MOST_PHOTOS_PER_LINK], 1):
        try:
            photo = page.download(url, max_bytes=page.MAX_PHOTO_BYTES, what="product photo")
            if not picker_grids.picture_opens(photo.content):
                raise page.PageUnreadable("it did not contain a readable photo.")
        except (OutsideServiceDown, page.PageUnreadable, ValueError) as error:
            skipped.append(f"{url}: {error}")
        else:
            tiles.append((f"{number}.{position}", photo.content))

    if skipped:
        _report(
            call,
            notices.COMPARISON_PHOTOS_SKIPPED,
            f"Page {number} {link} skipped declared photos: " + " | ".join(skipped),
        )
    grids = picker_grids.grids(f"Page {number} {link}", tiles, *picker_grids.RECORD_GRID)
    return [
        Image(
            label,
            file_store.save(
                f"sessions/{call.session_id}/comparisons/{call.pk}/{number}-{n}.jpg", grid
            ),
        )
        for n, (label, grid) in enumerate(grids, 1)
    ]


def _report(call: ToolCall, kind: notices.Kind, text: str) -> None:
    # There is deliberately no Product or ad for these notices to attach to.
    monitoring.failed(kind.name, text, session=str(call.session_id), tool=call.tool)
