"""What the Producer is given of the page and its library once it is read (#822)."""

from gateway.types import Image
from jobs import library_sheets, page, selling_facts
from jobs.library_items import library_line
from jobs.models import Job, Product
from jobs.watcher import MUSIC_ONLY

from . import picture_budget
from .loop import ToolResult

# How the page begins in a tool's answer, after what the tool itself says.
PAGE_HEADING = "What the page says (its words, prices, sale and product options):"


def with_the_page(job: Job, told: str, *, from_library_number: int = 1) -> ToolResult:
    """A tool's answer `told`, followed by the page, video notes and numbered library sheets."""
    words, pictures = page_view(job, from_library_number=from_library_number)
    return ToolResult(f"{told}\n\n{words}", pictures)


def page_words(product: Product) -> list[str]:
    """The shared product facts and reviews, without fetching any library pictures."""
    facts = product.selling_facts
    missing = (
        "Still reading the page's branding."
        if product.page_branding_queued_at is not None
        else selling_facts.NOT_ON_PAGE
    )
    parts = [
        PAGE_HEADING,
        page.for_model(product.page_text) or "(no text)",
        "Stock:",
        *(facts.get("stock") or [selling_facts.NOT_ON_PAGE]),
        "Rating:",
        facts.get("rating") or selling_facts.NOT_ON_PAGE,
        "Sale price ends:",
        *(facts.get("sale_ends") or [selling_facts.NOT_ON_PAGE]),
        "Shop logo:",
        "Shown in the picture labelled Shop logo." if product.shop_logo else missing,
        "Brand colours:",
        ", ".join(product.brand_colours) or missing,
    ]
    if product.page_reviews:
        parts += [
            "Reviews (buyers' words, separate from the shop's claims):",
            *product.page_reviews,
        ]
    return parts


def page_view(job: Job, *, from_library_number: int = 1) -> tuple[str, list[Image]]:
    """The page and videos in words, with the current library in words and pictures."""
    product = Product.objects.only(
        "page_text",
        "selling_facts",
        "shop_logo",
        "brand_colours",
        "page_branding_queued_at",
        "page_reviews",
    ).get(pk=job.product_id)
    parts = page_words(product)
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
    sheets, next_number = library_sheets.sheets_for_producer(
        job, from_library_number=from_library_number, most_sheets=picture_budget.MOST_LIBRARY_SHEETS
    )
    if sheets.entries:
        parts += [
            "The product library is shown on sheets. Name an item by its library number:",
            *(library_line(item) for item in sheets.entries.values()),
        ]
    elif not sheets.library_pictures:
        parts.append(f"No library pictures at or after number {from_library_number}.")
    unreadable = sheets.library_pictures - sheets.not_shown - len(sheets.entries)
    if unreadable:
        parts.append(f"Library pictures that couldn't be loaded: {unreadable}.")
    if next_number is not None:
        parts.append(
            f"There are {sheets.not_shown} more library pictures. Call see_page with "
            f"from_library_number {next_number} to see them."
        )
    logo = [Image("Shop logo", product.shop_logo)] if product.shop_logo else []
    return "\n".join(parts), [*logo, *sheets.images]
