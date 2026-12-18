"""What the Producer is told about the shop's real pictures (spec #1806 piece 1).

A real picture is a library item `library_items.is_original_shop_photo` accepts: it shows the
shop's exact product. `list_for` writes them as a list the Producer reads before the ideas,
before the plan and at a repair; `before_pictures` writes one line per new product shot, from
the plan's own photo boxes, right after the plan is saved. Facts only: nothing here refuses.
"""

from collections.abc import Iterable

from . import (
    colours,
    frame_words,
    library_items,
    on_screen_check,
    photo_polish,
    photo_quality,
    product_edges,
    product_options,
)
from .cut_and_send import ad_colour
from .library import LibraryEntry, library_of
from .models import Job, Scene
from .picture_rules import BEFORE_PICTURES, LAST_RESORT_FACT

MOST_LINES = 40  # Claude's number (spec #1806).
LIST_HEADING = "Real pictures of this product, by library number:"
_LEFT_OUT_KINDS = ("chart", "how-to")


def detail_line() -> int:
    from agents.shop_photo_detail import MIN_REAL_PIXELS

    return MIN_REAL_PIXELS


def real_pictures(job: Job) -> list[LibraryEntry]:
    """The real pictures usable for the ad's option, in-use ones first, charts and how-tos
    left out."""
    usable = product_options.usable(job, library_of(job))
    kept = [
        item
        for item in usable
        if library_items.is_original_shop_photo(item) and item.kind not in _LEFT_OUT_KINDS
    ]
    return sorted(kept, key=lambda item: (item.alone != "no", item.number))


def real_width(job: Job, item: LibraryEntry) -> float | None:
    """The picture's real detail across, as the detail line counts it."""
    measured = photo_quality.measure_file(job, item.file)
    if measured is None:
        return None
    return measured.measured_width / measured.enlargement


def list_for(job: Job) -> str:
    """The real-picture list as text, or "" when the library has none."""
    items = real_pictures(job)
    # Piece 18: page and owner photos get a video frame's words look once; one whose words
    # lie on the product or weren't checked leaves the list, as such a frame does.
    if frame_words.look_at_photos(job, items[:MOST_LINES]):
        items = real_pictures(job)
    if not items:
        return ""
    colour = colours.entry(ad_colour(job) or "").strip().lower()
    listed = items[:MOST_LINES]
    marks = product_edges.marks(job, listed)
    lines = [LIST_HEADING]
    lines += [_line(job, item, colour, marks[item.number]) for item in listed]
    if len(items) > MOST_LINES:
        lines.append(f"and {len(items) - MOST_LINES} more in the library")
    lines.append(product_edges.LIST_FACT)
    return "\n".join(lines)


def _line(job: Job, item: LibraryEntry, ad_colour_word: str, mark: product_edges.Mark) -> str:
    said = [f"{item.number}. {'In use' if item.alone == 'no' else 'Product alone'}. {item.label}"]
    said.append(mark.line())
    said.append(f"Colour {item.colour}.")
    if (
        ad_colour_word
        and item.colour != colours.NONE
        and item.colour.lower() not in ad_colour_word.split()
        and ad_colour_word != item.colour.lower()
    ):
        said.append(f"The ad's colour is {ad_colour_word}: draw_around changes only the colour.")
    width = real_width(job, item)
    if width is not None and width < detail_line():
        said.append(
            f"Under the {detail_line()} pixel detail line: it can start a drawing, it can't be "
            "kept as the shot."
        )
    elif width is not None:
        said.append(f"{round(width)} real pixels across.")
    said.append(f"From {library_items.came_from(item.source)}.")
    if library_items.from_customer(item):
        said.append(
            "From a customer's video on the shop's page: a face in it is redrawn as the ad's "
            "cast member."
        )
    if note := frame_words.note(item):
        said.append(note if note.endswith(".") else note + ".")
    if item.on_screen == on_screen_check.FAILS:
        reason = item.on_screen_note.strip().rstrip(".")
        said.append(f"The on-screen check said: {reason}.")
        said.append(photo_polish.list_line(job, item))
    return " ".join(said)


def shows_the_product(scene: Scene) -> bool:
    """The spec #1776 test: a scene that shows the product (not words only, product shown,
    not the owner's own footage)."""
    return (
        scene.on_screen != "text"
        and scene.kind != Scene.Kind.TEXT
        and scene.product_motion != "not shown"
        and scene.owner_video is None
    )


def before_pictures(job: Job, scenes: Iterable[Scene]) -> str:
    """One line per new scene that shows the product, from its plan boxes, then the last
    resort fact once when any shot has no real picture. "" when no scene needs a line."""
    shown = [scene for scene in scenes if shows_the_product(scene)]
    if not shown:
        return ""
    by_number = {item.number: item for item in library_of(job)}
    lines = [BEFORE_PICTURES]
    guessed = False
    for scene in sorted(shown, key=lambda scene: scene.number):
        line, guess = _shot_line(job, scene, by_number)
        lines.append(line)
        guessed = guessed or guess
    if guessed:
        lines.append(LAST_RESORT_FACT)
    return "\n".join(lines)


def _number(saved: str) -> int | None:
    return int(saved) if saved.isdecimal() else None


def _shot_line(job: Job, scene: Scene, by_number: dict[int, LibraryEntry]) -> tuple[str, bool]:
    s = scene.number
    if scene.start_photo is not None:
        n = scene.start_photo
        return f"Scene {s}: real picture {n} is the shot. use_shop_photo, library_item {n}.", False
    if (way := _number(scene.photo_this_way)) is not None:
        n = way
        item = by_number.get(n)
        why = _not_kept_why(job, item)
        cut = product_edges.mark(job, item) if not why and item is not None else None
        if cut is not None and cut.cut_off:
            whole = whole_pictures(job, exclude=n)
            others = (
                f" Real {'picture' if len(whole) == 1 else 'pictures'} "
                f"{', '.join(map(str, whole))} {'shows' if len(whole) == 1 else 'show'} the "
                "whole product."
                if whole
                else ""
            )
            return (
                f"Scene {s}: real picture {n} shows the product this way but {cut.why()}, so "
                "code does not draw around it: drawing this scene draws a new picture starting "
                f"from it.{others} To keep the real product, name a picture that shows the "
                f"whole product, or start the shot from picture {n} as it is (use_shop_photo, "
                f"library_item {n}, method crop), filmed as a push in.",
                False,
            )
        if not why:
            return (
                f"Scene {s}: real picture {n} shows the product this way. Code keeps picture "
                f"{n} and draws the scene around it when you draw this scene, so write the shot "
                "as a wider view of that picture's own moment. To draw this shot new instead, "
                "change the scene's plan first.",
                False,
            )
        return (
            f"Scene {s}: picture {n} shows the product this way but can't be kept as the shot "
            f"({why}). draw_product_shots draws a new picture starting from it.",
            False,
        )
    if (showing := _number(scene.photo_showing_shot)) is not None:
        n = showing
        if scene.saved_person_in_shot is False:
            # A product-only shot's photo_showing_shot is the photo that already shows it.
            return (
                f"Scene {s}: real picture {n} shows this shot. use_shop_photo, library_item {n}.",
                False,
            )
        return (
            f"Scene {s}: real picture {n}'s product goes into a drawn scene. use_shop_photo "
            "with real_product_in_scene.",
            False,
        )
    return (
        f"Scene {s}: no real picture shows the product this way, so the picture model will "
        "guess it.",
        True,
    )


def whole_pictures(job: Job, *, exclude: int | None = None) -> list[int]:
    """The library numbers of the real pictures that show the whole product (spec #1806
    Piece 13), among the ones the list names."""
    listed = [item for item in real_pictures(job)[:MOST_LINES] if item.number != exclude]
    marks = product_edges.marks(job, listed)
    return [item.number for item in listed if marks[item.number].whole]


def _not_kept_why(job: Job, item: LibraryEntry | None) -> str:
    if item is None or not library_items.is_original_shop_photo(item):
        return "it is not a real picture"
    width = real_width(job, item)
    if width is not None and width < detail_line():
        return f"under the {detail_line()} pixel detail line"
    if (pixels := photo_polish.too_few(job, item)) is not None:
        return (
            f"it failed the on-screen check ({photo_polish.reason(item)}) and its product is "
            f"only {round(pixels)} real pixels across, too few to polish"
        )
    return ""
