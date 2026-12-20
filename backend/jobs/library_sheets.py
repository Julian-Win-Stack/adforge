"""What the planner, and a scene's rewrite, are shown of the product (spec #210 point 9): the
page videos' moments as text, and the library as numbered sheets, several pictures to an
image, each picture's library number and label under it, so the 50 pictures a model takes in
one call hold the whole library. A library bigger than the sheets can show has its last
pictures left off, and the chat is told how many.

The plan names pictures by their library numbers. Its needs and colour photos are kept as
the product photos those numbers are (`photo_positions`), which the starting picture is made
from until cut-and-send replaces it."""

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import PIL.Image
from django.conf import settings

from adforge import file_store
from chat.models import Message
from gateway.gateway import past_the_safety_filter
from gateway.types import Image
from jobs.notices import warnings_for_ad

from . import notices, picker_grids, product_options
from .clip_judge import MOST_PICTURES
from .library import (
    CustomerPhoto,
    FaceSwapped,
    GraphicCut,
    LibraryEntry,
    LookFrame,
    OwnerPhoto,
    PagePhoto,
    ProductOnly,
    Recoloured,
    TrueCrop,
    Version,
    library_of,
    watch_of,
)
from .library_items import shown_to_pick
from .models import Job
from .notices import post_notice

# Each picture on a sheet is fitted in a square this many px a side.
SHEET_TILE = 600
CUSTOMER_SHEET = "Customers' photos {numbers} (numbered on their sheet)"


@dataclass(frozen=True)
class Sheets:
    """The library's sheets for one call: each sheet's picture and the numbers on it, how many
    pictures the library holds and how many of them no sheet shows."""

    images: list[Image]
    numbers: dict[Image, list[int]]
    library_pictures: int
    not_shown: int
    entries: dict[int, LibraryEntry]
    # The how-to photos shown whole, each also on its sheet.
    whole: frozenset[Image] = frozenset()

    def numbers_on(self, images: Sequence[Image]) -> set[int]:
        """The library numbers on `images`, which are some of these sheets or `one_by_one`'s."""
        return {number for image in images for number in self.numbers[image]}

    def one_by_one(self, job: Job, sheet: Image) -> list[Image]:
        """The pictures on `sheet`, each on a sheet of its own."""
        alone: list[Image] = []
        for number in self.numbers[sheet]:
            image = _sheet(job, [self.entries[number]], across=1)
            self.numbers[image] = [number]
            alone.append(image)
        return alone


def per_sheet() -> int:
    """How many pictures one sheet holds."""
    across: int = settings.LIBRARY_SHEET_ACROSS
    return across * across


def sheets_of(job: Job, *, drawn: bool = True, how_to: bool = False) -> Sheets:
    """`job`'s library on numbered sheets, its earliest pictures first, as many as the sheets
    can show. Each sheet is kept in the file store under a name made from what is on it, so
    the same library planned again makes none twice. Not `drawn`, only the counts are had.
    With `how_to`, each how-to photo the sheets show is also shown whole, after the sheets, in
    room taken from the sheets (#477). Only the items shown to pick
    (jobs.library_items.shown_to_pick), usable for the chosen product option
    (jobs.product_options)."""
    library = shown_to_pick(product_options.usable(job, library_of(job)))
    return _sheets_of(job, library, drawn=drawn, how_to=how_to)


def sheets_for_producer(
    job: Job, *, from_library_number: int, most_sheets: int, only: set[int] | None = None
) -> tuple[Sheets, int | None]:
    """A range of numbered sheets and the first number beyond that range, if any."""
    library = [
        item
        for item in library_of(job)
        if item.number >= from_library_number and (only is None or item.number in only)
    ]
    sheets = _sheets_of(job, library, skip_unreadable=True, most_sheets=most_sheets)
    next_number = library[-sheets.not_shown].number if sheets.not_shown else None
    if next_number is not None:
        _tell_once(
            job,
            notices.PRODUCER_LIBRARY_NOT_ALL_SHOWN,
            f"The Producer's library sheets starting at {from_library_number} have room for "
            f"{sheets.library_pictures - sheets.not_shown} pictures. A further "
            f"{sheets.not_shown} are available starting at library number {next_number}.",
        )
    return sheets, next_number


def customer_sheets(job: Job, items: list[LibraryEntry]) -> Sheets:
    """The accepted customer photos, on separate numbered sheets."""
    return _sheets_of(job, items, skip_unreadable=True)


def _sheets_of(
    job: Job,
    library: list[LibraryEntry],
    *,
    drawn: bool = True,
    how_to: bool = False,
    skip_unreadable: bool = False,
    most_sheets: int | None = None,
) -> Sheets:
    every_how_to = how_to_photos(library) if how_to else []
    whole = every_how_to[: MOST_PICTURES // 2]
    if drawn and len(whole) < len(every_how_to):
        _tell_once(
            job,
            notices.HOW_TO_NOT_ALL_SHOWN,
            f"The library has {len(every_how_to)} how-to photos; the planner is shown the first "
            f"{len(whole)} whole, so as many sheets still fit, and the rest on their sheets only.",
        )
    room = MOST_PICTURES if most_sheets is None else most_sheets
    shown = library[: (room - len(whole)) * per_sheet()]
    images: list[Image] = []
    numbers: dict[Image, list[int]] = {}
    entries = {item.number: item for item in shown}
    across: int = settings.LIBRARY_SHEET_ACROSS
    capacity = per_sheet()
    for start in range(0, len(shown) if drawn else 0, capacity):
        on_it = shown[start : start + capacity]
        try:
            image = _sheet(job, on_it, across=across)
        except OSError, PIL.Image.DecompressionBombError:
            if not skip_unreadable:
                raise
            readable = []
            for item in on_it:
                if _can_show(job, item):
                    readable.append(item)
                else:
                    entries.pop(item.number)
            if len(readable) == len(on_it):
                raise
            if not readable:
                continue
            on_it = readable
            image = _sheet(job, on_it, across=across)
        images.append(image)
        numbers[image] = [item.number for item in on_it]
    shown_whole: set[Image] = set()
    for item in whole if drawn else []:
        if item.number > len(shown):
            # Past what the sheets show: it isn't shown at all, as tell_not_shown says.
            continue
        image = Image(label=f"Library picture {item.number}, a how-to photo, whole", key=item.file)
        images.append(image)
        numbers[image] = [item.number]
        shown_whole.add(image)
    return Sheets(
        images=images,
        numbers=numbers,
        library_pictures=len(library),
        not_shown=len(library) - len(shown),
        entries=entries,
        whole=frozenset(shown_whole),
    )


def _can_show(job: Job, item: LibraryEntry) -> bool:
    try:
        if file_store.whole_picture(file_store.read(item.file)):
            return True
        reason = "the file isn't a complete picture"
    except OSError as error:
        reason = str(error)
    _tell_once(
        job,
        notices.PRODUCER_PHOTO_NOT_LOADED,
        f"Library item {item.number} couldn't be shown to the producer ({reason}). The Producer "
        "can carry on without it.",
        level=Message.Level.PROBLEM,
    )
    return False


def _tell_once(
    job: Job, kind: notices.Kind, text: str, *, level: Message.Level = Message.Level.INFO
) -> None:
    """Post `text` for the developer, once for the same words."""
    if all(warning["text"] != text for warning in warnings_for_ad(job)):
        post_notice(job, kind, text, level)


def how_to_photos(library: list[LibraryEntry]) -> list[LibraryEntry]:
    """The how-to photos in `library`: its items of kind how-to that aren't a version of
    another picture."""
    return [
        item for item in library if item.kind == "how-to" and not isinstance(item.source, Version)
    ]


def past_the_filter[Answer](
    job: Job, sheets: Sheets, ask: Callable[[list[Image]], Answer]
) -> tuple[Answer, list[Image]]:
    """`ask`'s answer shown `sheets`, and the pictures left out to get it (requirement 22): a
    sheet the safety filter refuses is shown again picture by picture, so only the pictures
    it refuses are left out. Raises the filter's BlockedBySafetyFilter when every try is
    refused."""
    answer, left_out = past_the_safety_filter(ask, sheets.images)
    split = [sheet for sheet in left_out if len(sheets.numbers[sheet]) > 1]
    if not split:
        return answer, _seen_on_a_sheet(job, sheets, left_out)
    alone = [image for sheet in split for image in sheets.one_by_one(job, sheet)]
    shown = sorted(
        [*(sheet for sheet in sheets.images if sheet not in left_out), *alone],
        key=lambda image: sheets.numbers[image][0],
    )
    answer, dropped = past_the_safety_filter(ask, shown, may_leave_out=lambda image: image in alone)
    return answer, _seen_on_a_sheet(
        job,
        sheets,
        sorted(
            [*dropped, *(sheet for sheet in left_out if sheet not in split)],
            key=lambda image: sheets.numbers[image][0],
        ),
    )


def _seen_on_a_sheet(job: Job, sheets: Sheets, left_out: list[Image]) -> list[Image]:
    """`left_out` without the whole how-to photos whose sheet was shown: the model saw those
    pictures there, smaller, which is posted for the developer."""
    seen = {
        number
        for image in sheets.images
        if image not in left_out and image not in sheets.whole
        for number in sheets.numbers[image]
    }
    kept: list[Image] = []
    for image in left_out:
        number = sheets.numbers[image][0]
        if image in sheets.whole and number in seen:
            _tell_once(
                job,
                notices.HOW_TO_NOT_ALL_SHOWN,
                f"The safety filter refused library picture {number}'s how-to photo shown "
                "whole: it was seen on its sheet only.",
            )
        else:
            kept.append(image)
    return kept


def named(left_out: list[Image]) -> list[str]:
    """The pictures `left_out` as a notice names them, such as "library picture 3"."""
    return [image.label.partition(" (")[0].lower() for image in left_out]


def tile_text(item: LibraryEntry) -> str:
    """What is written under a library picture on its sheet: its number and label, and for a
    look frame the video and second it is from."""
    text = f"{item.number}. {item.display_label}"
    if isinstance(item.source, LookFrame):
        text += f" (from the product's video {item.source.video} at {item.source.second:g} s)"
    return text


def _sheet(job: Job, items: list[LibraryEntry], *, across: int) -> Image:
    """`items` on one sheet, `across` to a row, kept in the file store under a name made from
    what is on it, so the same sheet asked for again is made once."""
    first, last = items[0].number, items[-1].number
    which = (
        f"{first} to {last}"
        if first != last and last - first + 1 == len(items)
        else ", ".join(str(item.number) for item in items)
    )
    if isinstance(items[0].source, CustomerPhoto):
        label = CUSTOMER_SHEET.format(numbers=which)
    elif first == last:
        label = f"Library picture {first} (numbered and labelled under it)"
    else:
        label = f"Library pictures {which} (each numbered and labelled under it)"
    return Image(label=label, key=_kept_sheet(job, items, across))


def _kept_sheet(job: Job, items: list[LibraryEntry], across: int) -> str:
    tiles = [(tile_text(item), item.file) for item in items]
    named = hashlib.sha256(json.dumps([across, SHEET_TILE, tiles]).encode()).hexdigest()[:24]
    return file_store.save_once(
        f"jobs/{job.pk}/sheets/{named}.jpg",
        lambda: picker_grids.grid(
            [(text, file_store.read(file)) for text, file in tiles],
            across,
            SHEET_TILE,
            label_under=True,
        ),
        whole=file_store.whole_picture,
    )


def tell_not_shown(job: Job, sheets: Sheets) -> None:
    """Tell the chat in red, with its warning line, how many of the library's pictures no
    sheet shows, once for the same count."""
    if not sheets.not_shown:
        return
    first = sheets.library_pictures - sheets.not_shown + 1
    which = (
        f"picture {first} is"
        if sheets.not_shown == 1
        else f"pictures {first} to {sheets.library_pictures} are"
    )
    text = (
        f"The product's library has {sheets.library_pictures} pictures, more than the "
        f"{first - 1} the planner can be shown, so {sheets.not_shown} of them are not "
        f"shown: {which} left out when the ad is planned or a scene is rewritten."
    )
    if all(warning["text"] != text for warning in warnings_for_ad(job)):
        post_notice(job, notices.PLANNER_NOT_SHOWN, text, Message.Level.PROBLEM)


def moments_text(job: Job, *, positions: set[int] | None = None) -> str:
    """Every moment of `job`'s watched page videos, one a line, in the videos' order: its
    video, its number, its seconds, what happens and what is on screen. Empty when no video
    has any."""
    lines = []
    videos = job.product.videos.filter(watched__isnull=False)
    if positions is not None:
        videos = videos.filter(position__in=positions)
    for video in videos.order_by("position"):
        watched = watch_of(video)
        for moment in watched.moments if watched else []:
            lines.append(
                f"Video {video.position}, moment {moment.number}, {moment.start:g}-"
                f"{moment.end:g} s: {moment.happens} On screen: {moment.on_screen}"
            )
    return "\n".join(lines)


def recoloured_numbers(job: Job) -> set[int]:
    """The library numbers of `job`'s recoloured pictures."""
    return {item.number for item in library_of(job) if isinstance(item.source, Recoloured)}


def photo_positions(job: Job) -> dict[int, int]:
    """The product photo each library picture is, by library number, as the photo's
    position: a page photo's own, the photo the shop owner sent, the video picture kept for a
    look frame, and for a graphic cut or a version of another picture that picture's.
    A picture with no product photo, such as an owner part's, isn't in it."""
    photos = list(job.product.photos.filter(from_customer=False).select_related("from_video"))
    by_number: dict[int, int] = {}
    for item in library_of(job):
        position: int | None = None
        match item.source:
            case PagePhoto(photo=photo):
                position = next((p.position for p in photos if p.position == photo), None)
            case OwnerPhoto(original=original):
                position = next((p.position for p in photos if p.file == original), None)
            case LookFrame(video=video, second=second):
                position = next(
                    (
                        p.position
                        for p in photos
                        if p.from_video is not None
                        and p.from_video.position == video
                        # The watcher keeps the video picture at the look frame's own second.
                        and p.at_second == second
                    ),
                    None,
                )
            case (
                ProductOnly(of=of)
                | TrueCrop(of=of)
                | Recoloured(of=of)
                | FaceSwapped(of=of)
                | GraphicCut(of=of)
            ):
                position = by_number.get(of)
        if position is not None:
            by_number[item.number] = position
    return by_number
