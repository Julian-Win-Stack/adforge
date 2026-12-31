"""What the Producer is given of the page and its library once it is read (#822)."""

from collections.abc import Sequence

from django.conf import settings

from chat.models import Session
from gateway.types import Happened, Image, ToolUse
from jobs import joined_pages, library_sheets, page, product_options, real_pictures, selling_facts
from jobs.library import LookFrame, library_of
from jobs.library_items import library_line
from jobs.models import Job, Product, ProductVideo
from jobs.watcher import MUSIC_ONLY

from . import picture_budget
from .loop import ToolResult
from .models import SystemNote
from .producer_history import CUSTOMER_VIDEO_WORDS_HEADING

# How the page begins in a tool's answer, after what the tool itself says.
PAGE_HEADING = "What the page says (its words, prices, sale and product options):"
NO_PRODUCT_PHOTO_OWNER = (
    "I couldn't find a photo of your product on the page. Attach one and I'll make the ad."
)
NO_PRODUCT_PHOTO_FACT = (
    "Every scene is made from a product photo, so ask the shop owner to attach at least one."
)


def with_the_page(job: Job, told: str, *, from_library_number: int = 1) -> ToolResult:
    """A tool's answer `told`, followed by the page, video notes and numbered library sheets."""
    words, pictures = page_view(job, from_library_number=from_library_number)
    return ToolResult(f"{told}\n\n{words}", pictures)


def holds_the_page(conversation: Sequence[Happened]) -> bool:
    """Whether any item of `conversation` gives the page's words."""
    return any(
        PAGE_HEADING in (item.result if isinstance(item, ToolUse) else getattr(item, "text", ""))
        for item in conversation
    )


def give_page_once(session: Session, conversation: Sequence[Happened]) -> bool:
    """Add a note with the page's words when the Producer's conversation, as it will be shown,
    has none and no pasted-page note asks for see_page (#1390). Covers a chat summarized
    before the page went into the summary recovery note, and a read whose answer had no page
    (no product photo yet). Says whether a note was added."""
    from .page_reads import owed
    from .producer_summary import with_summaries

    product = Product.objects.filter(session=session).first()
    if product is None or not product.page_text:
        return False
    # The app's own call hands the page over next.
    if owed(session) is not None:
        return False
    shown = with_summaries(session, conversation)
    if holds_the_page(shown):
        return False
    # A pasted page's note already tells the Producer to call see_page for it.
    pasted = {
        f"note:{pk}"
        for pk in session.system_notes.filter(kind=SystemNote.Kind.PAGE_PASTED).values_list(
            "pk", flat=True
        )
    }
    if any(item.source_id in pasted for item in shown):
        return False
    SystemNote.objects.create(
        session=session, kind=SystemNote.Kind.PAGE_WORDS, text="\n".join(page_words(product))
    )
    return True


def give_customer_photos(session: Session, conversation: Sequence[Happened]) -> bool:
    """Give the new customer photos with the page, or as later passive evidence."""
    from .page_customer_photos import ACTIVE, accepted_runs

    if not settings.CUSTOMER_PHOTOS or not holds_the_page(conversation):
        return False
    job = session.jobs.select_related("product").order_by("-number").first()
    if job is None:
        return False
    if accepted_runs().filter(product_id=job.product_id, status__in=ACTIVE).exists():
        return False
    photos = product_options.usable(job, real_pictures.customer_pictures(job))
    if not photos:
        return False
    earlier = list(
        session.system_notes.filter(kind=SystemNote.Kind.CUSTOMER_PHOTOS).values_list(
            "fact", flat=True
        )
    )
    seen = {tuple(photo) for fact in earlier for photo in (fact or {}).get("photos", [])}
    unseen = [item for item in photos if (item.number, item.file) not in seen]
    if not unseen:
        return False
    sheets = library_sheets.customer_sheets(job, unseen)
    items = list(sheets.entries.values())
    if not items:
        return False
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.CUSTOMER_PHOTOS,
        text="\n".join(real_pictures.customer_lines(job, items, include_fact=not earlier)),
        pictures=[{"label": image.label, "key": image.key} for image in sheets.images],
        fact={"photos": [[item.number, item.file] for item in items]},
    )
    return True


def page_words(product: Product) -> list[str]:
    """The shared product facts and reviews, without fetching any library pictures."""
    parts = [PAGE_HEADING, page.for_model(product.page_text) or "(no text)", *page_facts(product)]
    if product.page_reviews:
        parts += [
            "Reviews (buyers' words, separate from the shop's claims):",
            *product.page_reviews,
        ]
    for joined in joined_pages.pages_of(product):
        parts += _joined_words(joined)
    return parts


def _joined_words(joined: joined_pages.JoinedPage) -> list[str]:
    """A joined page's words and facts, each under the name of the piece it is for."""
    parts = [
        joined_pages.heading(joined),
        page.for_model(joined.page_text) or "(no text)",
        f"Stock of {joined.name}:",
        *(joined.stock or [selling_facts.NOT_ON_PAGE]),
        f"Rating of {joined.name}:",
        joined.rating or selling_facts.NOT_ON_PAGE,
    ]
    if joined.reviews:
        parts += [f"Reviews of {joined.name} (buyers' words):", *joined.reviews]
    return parts


def page_facts(product: Product) -> list[str]:
    """The page's short facts, which can change after the page was read without a tool call:
    stock, rating, and the branding read in the background."""
    facts = product.selling_facts
    missing = (
        "Still reading the page's branding."
        if product.page_branding_queued_at is not None
        else selling_facts.NOT_ON_PAGE
    )
    return [
        "Stock:",
        *(facts.get("stock") or [selling_facts.NOT_ON_PAGE]),
        "Rating:",
        facts.get("rating") or selling_facts.NOT_ON_PAGE,
        "Shop logo:",
        "Shown in the picture labelled Shop logo." if product.shop_logo else missing,
        "Brand colours:",
        ", ".join(product.brand_colours) or missing,
    ]


def page_view(job: Job, *, from_library_number: int = 1) -> tuple[str, list[Image]]:
    """The page and videos in words, with the current library in words and pictures."""
    from .page_video_watch import WATCHING, in_progress

    product = Product.objects.only(
        "page_text",
        "selling_facts",
        "shop_logo",
        "brand_colours",
        "page_branding_queued_at",
        "page_reviews",
        "joined_pages",
    ).get(pk=job.product_id)
    parts = page_words(product)
    if in_progress(job):
        parts.append(WATCHING)
    parts += _video_words(job)
    sheets, next_number = library_sheets.sheets_for_producer(
        job, from_library_number=from_library_number, most_sheets=picture_budget.MOST_LIBRARY_SHEETS
    )
    parts += _library_words(sheets, from_library_number, next_number)
    logo = [Image("Shop logo", product.shop_logo)] if product.shop_logo else []
    return "\n".join(parts), [*logo, *sheets.images]


def page_video_view(job: Job) -> tuple[list[str], list[Image]]:
    """The new evidence from the page's videos for the Producer's next conversation."""
    positions = set(
        job.product.videos.exclude(source_url="")
        .filter(watched__isnull=False)
        .values_list("position", flat=True)
    )
    words = _video_words(job, positions=positions)
    numbers = {
        item.number
        for item in library_of(job)
        if isinstance(item.source, LookFrame) and item.source.video in positions
    }
    if not numbers:
        return words, []
    first = min(numbers)
    sheets, next_number = library_sheets.sheets_for_producer(
        job,
        from_library_number=first,
        most_sheets=picture_budget.MOST_LIBRARY_SHEETS,
        only=numbers,
    )
    return [*words, *_library_words(sheets, first, next_number)], sheets.images


def _video_words(job: Job, *, positions: set[int] | None = None) -> list[str]:
    parts: list[str] = []
    moments = library_sheets.moments_text(job, positions=positions)
    if moments:
        parts += ["Moments in the product videos:", moments]
    videos = job.product.videos.exclude(transcript__in=("", MUSIC_ONLY))
    if positions is not None:
        videos = videos.filter(position__in=positions)
    shop_words: list[str] = []
    customer_words: list[str] = []
    for position, transcript, place in videos.order_by("position").values_list(
        "position", "transcript", "place"
    ):
        words = customer_words if place == ProductVideo.Place.CUSTOMER else shop_words
        words.append(f"Video {position}: {transcript}")
    if shop_words:
        parts += ["What the shop says in its product videos:", *shop_words]
    if customer_words:
        parts += [CUSTOMER_VIDEO_WORDS_HEADING, *customer_words]
    return parts


def _library_words(
    sheets: library_sheets.Sheets, from_library_number: int, next_number: int | None
) -> list[str]:
    parts: list[str] = []
    if sheets.entries:
        parts += [
            "The product library is shown on sheets. Name an item by its library number:",
            *(library_line(item, show_photo_side=True) for item in sheets.entries.values()),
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
    return parts
