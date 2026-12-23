"""Which photos go to the picture model as the ad's product, and in what form (#1556).

Only the shop's real pictures go as the product: a page photo, an original product photo
sent by the owner, a cut from a page graphic, a look frame, or a true crop. The picture
model mixes every picture marked as the product, so a redrawn copy drags it away from
the real one."""

from collections.abc import Iterable, Set
from dataclasses import dataclass, field

from . import joined_pages, library_items, notices, side_photos
from .library import (
    CustomerPhoto,
    GraphicCut,
    LibraryEntry,
    LookFrame,
    OwnerPhoto,
    PagePhoto,
    TrueCrop,
)
from .models import Job

# When none of the planned product photos is real, this many of the ad's real photos go.
MOST_UNPLANNED = 3
LINE = "The ad's product, a real photo of it. Match its design, colours and lettering."
# The same for a joined product: every photo says which piece it shows, none the lesser one.
PIECE_LINE = (
    "The ad's product is {names} together. This is a real photo of the {name}. Match its design, "
    "colours and lettering."
)
# How the code-change lines `chosen` gives start: photos that all show a face, and photos
# none of which shows the scene's colour.
ALL_FACES = "Every real photo of the product shows a face"
NOT_IN_COLOUR = "No real photo sent as the product shows it in"
CHANGES = (ALL_FACES, NOT_IN_COLOUR)


@dataclass(frozen=True)
class Chosen:
    """The real photos that go as the product, close-ups first; the colour they are drawn in
    when none of them shows the scene's colour (blank otherwise); and the lines for the tool's
    list of code changes."""

    photos: list[LibraryEntry]
    changes: list[str]
    draw_in: str = ""
    # The pieces of a joined product (jobs.joined_pages); empty for any other.
    pieces: list[joined_pages.Piece] = field(default_factory=list)

    def line(self, item: LibraryEntry) -> str:
        """What the picture model is told about the real photo `item`."""
        if self.pieces:
            piece = joined_pages.piece_with(self.pieces, item.number)
            told = PIECE_LINE.format(names=joined_pages.names_of(self.pieces), name=piece.name)
            if self.draw_in and piece == self.pieces[0]:
                told += f" Draw the {piece.name} in {self.draw_in}."
            return told
        if not self.draw_in:
            return LINE
        return (
            f"The ad's product, a real photo of it in {item.colour}. Match its design and "
            f"lettering, and draw the product in {self.draw_in}."
        )


def chosen(
    job: Job,
    planned: Iterable[int],
    *,
    leave_out: Set[int] = frozenset(),
    colour: str = "",
) -> Chosen:
    """The real photos among `planned` (the scene's product photos), leaving out the numbers
    in `leave_out`. When some are left and none of them is real, up to MOST_UNPLANNED of the
    ad's other real photos, faceless ones in `colour` first (none when nothing is planned, as
    before). Only the faceless ones when any is faceless; of those, only the ones in `colour`
    (the scene's planned colour) or in no one colour when any is. None is ever repainted: when
    none shows `colour`, they go as they are, marked to draw the product in `colour`. Each
    goes in the form `sent_as` gives. Of a joined product each piece's photos are chosen this
    way on their own, and a piece the plan names no photo of goes with its best one."""
    real = [item for item in real_photos(job) if item.number not in leave_out]
    planned = list(planned)
    pieces = joined_pages.pieces_of(job.product)
    if not pieces:
        return _chosen(job, real, planned, leave_out, colour)
    parts = []
    for own in joined_pages.by_piece(pieces, real):
        named = [item.number for item in own if item.number in planned]
        if not named and own:
            named = [_best(job, own, planned).number]
        parts.append(_chosen(job, own, named, leave_out, colour))
    return Chosen(
        [item for part in parts for item in part.photos],
        [line for part in parts for line in part.changes],
        parts[0].draw_in,
        pieces,
    )


@dataclass(frozen=True)
class PiecePhoto:
    piece: joined_pages.Piece
    item: LibraryEntry

    @property
    def name(self) -> str:
        return self.piece.name


def piece_photos(
    job: Job, planned: Iterable[int], *, leave_out: Set[int] = frozenset()
) -> list[PiecePhoto]:
    """One real photo of each piece of a joined product, the chat's own page's first: one the
    plan names when it names one, a faceless one first. Empty when no page was joined."""
    pieces = joined_pages.pieces_of(job.product)
    if not pieces:
        return []
    wanted = list(planned)
    real = [item for item in real_photos(job) if item.number not in leave_out]
    return [
        PiecePhoto(piece, _best(job, own, wanted))
        for piece, own in zip(pieces, joined_pages.by_piece(pieces, real), strict=True)
        if own
    ]


def _best(job: Job, photos: list[LibraryEntry], planned: list[int]) -> LibraryEntry:
    return min(photos, key=lambda item: (item.number not in planned, has_face(job, item)))


def _chosen(
    job: Job, real: list[LibraryEntry], planned: list[int], leave_out: Set[int], colour: str
) -> Chosen:
    by_number = {item.number: item for item in real}
    wanted = [number for number in dict.fromkeys(planned) if number not in leave_out]
    photos = [by_number[number] for number in wanted if number in by_number]
    if wanted and not photos:
        photos = sorted(real, key=lambda item: (has_face(job, item), not _in(item, colour)))[
            :MOST_UNPLANNED
        ]
        if photos:
            notices.post_once(
                job,
                notices.UNPLANNED_REAL_PHOTOS,
                f"The plan's product photos ({', '.join(map(str, wanted))}) hold no real photo "
                "of the product, so the ad's real photos "
                f"{', '.join(str(item.number) for item in photos)} went as the product.",
            )
    changes: list[str] = []
    faceless = [item for item in photos if not has_face(job, item)]
    if photos and not faceless:
        several = len(photos) > 1
        changes.append(
            f"{ALL_FACES}, so photo{'s' if several else ''} "
            f"{', '.join(str(item.number) for item in photos)} went as the product, each cut "
            "to the product where a crop could be made, the face not redrawn."
        )
    else:
        photos = faceless
    in_colour = [item for item in photos if _in(item, colour)]
    if in_colour or not photos:
        return Chosen(_close_ups_first(in_colour), changes)
    changes.append(
        f"{NOT_IN_COLOUR} {colour}, so photos "
        f"{', '.join(str(item.number) for item in photos)} went in their own colour, not "
        f"repainted, each marked to draw the product in {colour}."
    )
    return Chosen(_close_ups_first(photos), changes, draw_in=colour)


def _in(item: LibraryEntry, colour: str) -> bool:
    """Whether `item` shows the product in `colour`, or in no one colour."""
    return not colour or item.colour in (colour, "none")


def sent_as(job: Job, item: LibraryEntry) -> LibraryEntry:
    """What the real photo `item` goes as: its true crop around the product when it needs one
    (it isn't the product alone, or it shows a face) and the side picker's box makes one or
    the library holds one; else itself. Never face-swapped, recoloured or redrawn."""
    face = has_face(job, item)
    if not face and not library_items.needs_product_only(item):
        return item
    if isinstance(item.source, PagePhoto) and (answer := side_photos.answer_of(job)):
        made = side_photos.true_crop(job, item, side_photos.box_of(answer, item.number))
        if isinstance(made, LibraryEntry):
            return made
    held = library_items.in_the_library(job, TrueCrop(of=item.number))
    if held is not None:
        return held
    if face:
        notices.post_once(
            job,
            notices.REAL_PHOTO_WITH_A_FACE_WHOLE,
            f"Library photo {item.number} shows a stranger's face and went as the product "
            "whole: no crop around the product could be made.",
        )
    return item


def real_photos(job: Job) -> list[LibraryEntry]:
    """The ad's real pictures, close-ups first, excluding how-to pictures."""
    owner_files = set(job.product.photos.filter(from_customer=False).values_list("file", flat=True))
    return _close_ups_first(
        item
        for item in library_items.originals(job)
        if library_items.is_original_shop_photo(item)
        and item.kind != "how-to"
        and (not isinstance(item.source, OwnerPhoto) or item.source.original in owner_files)
    )


def has_face(job: Job, item: LibraryEntry) -> bool:
    """Whether the real photo `item` shows a stranger's face (ProductPhoto.has_face)."""
    photos = job.product.photos
    if isinstance(item.source, GraphicCut):
        return item.source.has_face
    if isinstance(item.source, PagePhoto):
        return photos.filter(
            position=item.source.photo, from_customer=False, has_face=True
        ).exists()
    if isinstance(item.source, CustomerPhoto):
        return photos.filter(position=item.source.photo, from_customer=True, has_face=True).exists()
    if isinstance(item.source, OwnerPhoto):
        return photos.filter(file=item.source.original, from_customer=False, has_face=True).exists()
    if isinstance(item.source, LookFrame):
        return frame_face_status(job, item.source) is True
    return False


def frame_face_status(job: Job, source: LookFrame) -> bool | None:
    """A stored face assessment at the frame's exact video position and time."""
    assessments = list(
        job.product.photos.filter(
            from_video__position=source.video, at_second=source.second
        ).values_list("has_face", flat=True)
    )
    return any(assessments) if assessments else None


def _close_ups_first(items: Iterable[LibraryEntry]) -> list[LibraryEntry]:
    """The product alone first, then the side photos, each by number."""
    return sorted(items, key=lambda item: (item.alone != "yes", item.kind != "side", item.number))
