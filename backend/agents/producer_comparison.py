"""Read product pages for advice without starting an ad or changing the chat's Product."""

import contextvars
import json
import logging
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.db import connection
from pydantic import Field

from adforge import file_store, monitoring
from adforge.retry import OutsideServiceDown, with_retries
from chat.models import Session
from gateway.types import Image
from jobs import firecrawl, notices, page, page_source, page_text, picker_grids, step_lines

from .loop import Refused, Tool, ToolResult
from .models import COMPARE_PRODUCT_PAGES, ToolCall

logger = logging.getLogger(__name__)

MOST_LINKS = 5
MOST_PHOTOS_PER_LINK = 8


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

        return ToolResult(
            "\n\n".join(result.text for result in results),
            [photo for result in results for photo in result.pictures],
        )


def _compare(call: ToolCall, number: int, link: str) -> ToolResult:
    """Read one link and keep a failed read in order alongside the other answers."""
    try:
        return _read(call, number, link)
    except (
        firecrawl.FirecrawlFailed,
        OutsideServiceDown,
        page.PageUnreadable,
        ValueError,
    ) as error:
        _report(call, notices.COMPARISON_PAGE_UNREADABLE, f"Page {number} {link}: {error}")
        return ToolResult(f"Page {number}: {link}\nCould not read this page: {error}", [])
    finally:
        connection.close()


def _read(call: ToolCall, number: int, link: str) -> ToolResult:
    page.product_link(link)
    with_retries(lambda: page.check_where_it_points(link))
    source = page_source.current_source() or firecrawl
    key = file_store.save_once(
        _page_key(call, number),
        lambda: json.dumps(source.read_page(link), ensure_ascii=False).encode(),
        whole=_whole_answer,
    )
    answer = json.loads(file_store.read(key))
    download = firecrawl.as_download(answer, link)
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


def _page_key(call: ToolCall, number: int) -> str:
    return f"sessions/{call.session_id}/comparisons/{call.pk}/page-{number}.json"


def _whole_answer(data: bytes) -> bool:
    try:
        return isinstance(json.loads(data), dict)
    except ValueError:
        return False


def kept_page(session: Session, link: str) -> str | None:
    """Find the raw Firecrawl answer for this exact URL from a completed comparison."""
    comparisons = session.tool_calls.filter(
        tool=COMPARE_PRODUCT_PAGES, answer="made", arguments__links__contains=[link]
    ).order_by("-pk")
    for compared in comparisons:
        links: list[str] = compared.arguments["links"]
        for number, chosen in enumerate(links, 1):
            if chosen == link and file_store.exists(key := _page_key(compared, number)):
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
