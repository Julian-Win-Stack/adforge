"""Which photos go to the picture model as the ad's product, and in what form (#1556).

Only the shop's real photos go as the product: a photo from the page or one the owner sent,
as it came, or a true crop of one. Never a video frame, a face-swapped copy or a picture the
app drew: the picture model mixes every picture marked as the product, so a redrawn or
blurred copy drags the drawn product away from the real one."""

from collections.abc import Iterable, Set
from dataclasses import dataclass

from . import library_items, side_photos
from .library import LibraryEntry, OwnerPhoto, PagePhoto, TrueCrop, library_of
from .models import Job

# When none of the planned product photos is real, this many of the ad's real photos go.
MOST_UNPLANNED = 3
LINE = "The ad's product, a real photo of it. Match its design, colours and lettering."


@dataclass(frozen=True)
class Chosen:
    """The real photos that go as the product, close-ups first, and the line for the tool's
    list of code changes when every one of them shows a face (blank otherwise)."""

    photos: list[LibraryEntry]
    change: str


def chosen(job: Job, planned: Iterable[int], *, leave_out: Set[int] = frozenset()) -> Chosen:
    """The real photos among `planned` (the scene's product photos), leaving out the numbers
    in `leave_out`; up to MOST_UNPLANNED of the ad's real photos when some are left and none
    of them is real (none when nothing is planned, as before).
    Only the faceless ones when any is faceless. Each goes in the form `sent_as` gives."""
    real = {item.number: item for item in real_photos(job) if item.number not in leave_out}
    wanted = [number for number in dict.fromkeys(planned) if number not in leave_out]
    photos = [real[number] for number in wanted if number in real]
    if wanted and not photos:
        photos = list(real.values())[:MOST_UNPLANNED]
    faceless = [item for item in photos if not _has_face(job, item)]
    if faceless or not photos:
        return Chosen(_close_ups_first(faceless), "")
    numbers = ", ".join(str(item.number) for item in photos)
    change = (
        f"Every real photo of the product shows a face, so photo{'s' if len(photos) > 1 else ''} "
        f"{numbers} went as the product, each cut to the product where a crop could be made, "
        "the face not redrawn."
    )
    return Chosen(_close_ups_first(photos), change)


def sent_as(job: Job, item: LibraryEntry) -> LibraryEntry:
    """What the real photo `item` goes as: itself, or, when it shows a face, its true crop
    around the product where the library holds one or the side picker's box makes one. Never
    face-swapped, recoloured or redrawn."""
    if not _has_face(job, item):
        return item
    if isinstance(item.source, PagePhoto) and (answer := side_photos.answer_of(job)):
        made = side_photos.true_crop(job, item, side_photos.box_of(answer, item.number))
        if isinstance(made, LibraryEntry):
            return made
    return next(
        (
            each
            for each in library_of(job)
            if isinstance(each.source, TrueCrop) and each.source.of == item.number
        ),
        item,
    )


def real_photos(job: Job) -> list[LibraryEntry]:
    """The ad's real photos of the product, close-ups first: page photos and owner photos as
    they came, not how-to photos."""
    return _close_ups_first(
        item
        for item in library_items.originals(job)
        if library_items.is_original_shop_photo(item) and item.kind != "how-to"
    )


def _close_ups_first(items: Iterable[LibraryEntry]) -> list[LibraryEntry]:
    """The product alone first, then the side photos, each by number."""
    return sorted(items, key=lambda item: (item.alone != "yes", item.kind != "side", item.number))


def _has_face(job: Job, item: LibraryEntry) -> bool:
    photos = job.product.photos
    if isinstance(item.source, PagePhoto):
        found = photos.filter(position=item.source.photo).first()
    elif isinstance(item.source, OwnerPhoto):
        found = photos.filter(file=item.source.original).first()
    else:
        return False
    return found is not None and found.has_face
