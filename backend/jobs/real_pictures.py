"""The shop's usable pictures, as the Producer reads them before planning or a fix."""

from . import library_items, photo_quality, product_options
from .library import LibraryEntry, library_of
from .models import Job

LIST_HEADING = "Real pictures of this product, by library number:"
MOST_LINES = 40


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
    if not items:
        return ""
    lines = [LIST_HEADING, *(_line(job, item) for item in items[:MOST_LINES])]
    if len(items) > MOST_LINES:
        lines.append(f"and {len(items) - MOST_LINES} more in the library")
    return "\n".join(lines)


def _line(job: Job, item: LibraryEntry) -> str:
    use = "In use" if item.alone == "no" else "Product alone"
    facts = [f"{item.number}. {use}. {item.label} Colour {item.colour}."]
    width = real_width(job, item)
    if width is not None:
        minimum = detail_line()
        if width < minimum:
            facts.append(
                f"Under the {minimum} pixel detail line: it can start a drawing, it can't be "
                "kept as the shot."
            )
        else:
            facts.append(f"{round(width)} real pixels across.")
    facts.append(f"From {library_items.came_from(item.source)}.")
    return " ".join(facts)
