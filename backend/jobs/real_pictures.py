"""The shop's usable pictures, as the Producer reads them before planning or a fix."""

from . import (
    customer_face,
    cut_and_send,
    frame_words,
    library_items,
    photo_quality,
    product_edges,
    product_options,
)
from .library import LibraryEntry, library_of
from .models import Job

LIST_HEADING = "Real pictures of this product, by library number:"
MOST_LINES = 40
IN_USE = "In use"
PRODUCT_ALONE = "Product alone"
REAL_PIXEL_WIDTH = "real pixels across."
UNDER_DETAIL_LINE = (
    "Under the {minimum} pixel detail line: it can start a drawing, it can't be kept as the shot."
)
MORE_PICTURES = "and {count} more in the library"
DRAW_AROUND_COLOUR = "The ad's colour is {colour}: draw_around changes only the colour."


def detail_line() -> int:
    from agents.shop_photo_detail import MIN_REAL_PIXELS

    return MIN_REAL_PIXELS


def real_pictures(job: Job) -> list[LibraryEntry]:
    """The ad's usable original pictures, with photos of the product in use first."""
    usable = product_options.usable(job, library_of(job))
    originals = (
        item
        for item in usable
        if library_items.is_original_shop_photo(item) and item.kind not in ("chart", "how-to")
    )
    return sorted(originals, key=lambda item: (item.alone != "no", item.number))


def real_width(job: Job, item: LibraryEntry) -> float | None:
    """The frame's width in real pixels, without enlargement."""
    measurement = photo_quality.measure_file(job, item.file)
    if measurement is None:
        return None
    return measurement.measured_width / measurement.enlargement


def list_for(job: Job) -> str:
    items = real_pictures(job)
    if frame_words.look_at_photos(job, items[:MOST_LINES]):
        items = real_pictures(job)
    if not items:
        return ""
    lines = [LIST_HEADING, *(_line(job, item) for item in items[:MOST_LINES])]
    if len(items) > MOST_LINES:
        lines.append(MORE_PICTURES.format(count=len(items) - MOST_LINES))
    lines.append(product_edges.LIST_FACT)
    return "\n".join(lines)


def _line(job: Job, item: LibraryEntry) -> str:
    use = IN_USE if item.alone == "no" else PRODUCT_ALONE
    label = " ".join(item.label.split())
    facts = [f"{item.number}. {use}. {label} Colour {item.colour}."]
    width = real_width(job, item)
    if width is not None:
        minimum = detail_line()
        if width < minimum:
            facts.append(UNDER_DETAIL_LINE.format(minimum=minimum))
        else:
            facts.append(f"{round(width)} {REAL_PIXEL_WIDTH}")
    origin = " ".join(library_items.came_from(item.source).split())
    facts.append(f"From {origin}.")
    on_screen = library_items.not_for_on_screen_use(item.on_screen, item.on_screen_note).strip()
    if on_screen:
        facts.append(on_screen if on_screen.endswith((".", "!", "?")) else on_screen + ".")
    colour = cut_and_send.ad_colour(job)
    if colour and item.colour not in ("", "none", colour):
        facts.append(DRAW_AROUND_COLOUR.format(colour=colour))
    if library_items.from_customer(item):
        facts.append(customer_face.SOURCE_FACT)
    if words := frame_words.note(item):
        facts.append(words if words.endswith(".") else f"{words}.")
    facts.append(product_edges.mark(job, item).line())
    return " ".join(facts)
