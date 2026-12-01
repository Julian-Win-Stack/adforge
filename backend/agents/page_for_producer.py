"""What the Producer is given of the page and its library once it is read (#822)."""

from gateway.types import Image
from jobs import library_sheets, page
from jobs.library_items import library_line
from jobs.models import Job
from jobs.watcher import MUSIC_ONLY

from .loop import ToolResult

# How the page begins in a tool's answer, after what the tool itself says.
PAGE_HEADING = "What the page says (its words, prices, sale and product options):"


def with_the_page(job: Job, told: str) -> ToolResult:
    """A tool's answer `told`, followed by the page, video notes and numbered library sheets."""
    words, pictures = page_view(job)
    return ToolResult(f"{told}\n\n{words}", pictures)


def page_view(job: Job) -> tuple[str, list[Image]]:
    """The page and videos in words, with the current library in words and pictures."""
    parts = [
        PAGE_HEADING,
        page.for_model(job.page_text) or "(no text)",
    ]
    moments = library_sheets.moments_text(job)
    if moments:
        parts += ["Moments in the product videos:", moments]
    said = [
        f"Video {position}: {transcript}"
        for position, transcript in job.videos.exclude(transcript__in=("", MUSIC_ONLY))
        .order_by("position")
        .values_list("position", "transcript")
    ]
    if said:
        parts += ["What the shop says in its product videos:", *said]
    sheets = library_sheets.sheets_for_producer(job)
    if sheets.entries:
        parts += [
            "The product library is shown on sheets. Name an item by its library number:",
            *(library_line(item) for item in sheets.entries.values()),
        ]
    unreadable = sheets.library_pictures - sheets.not_shown - len(sheets.entries)
    if unreadable:
        parts.append(f"Library pictures that couldn't be loaded: {unreadable}.")
    if sheets.not_shown:
        parts.append(f"Library pictures beyond the room available for sheets: {sheets.not_shown}.")
    return "\n".join(parts), sheets.images
