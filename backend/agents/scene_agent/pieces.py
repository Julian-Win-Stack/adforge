"""The pieces of a joined product (jobs.joined_pages) in one picture. Each piece is found,
redrawn and checked by itself, from its own real photos, the way a product with no joined page
is. With no joined page every function here does what the one-product step does."""

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from chat.models import Message
from jobs import as_the_product, joined_pages, notices, scene_references
from jobs.joined_pages import Alone, Piece
from jobs.models import ProducedItem, Scene
from jobs.threads import page_photo_answers

from . import product_redraw, zoom_after_draw
from .photos import SelectedPhoto, numbered

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PieceShown:
    """One piece, and the real photos of it a picture is redrawn from and checked against, the
    one it was drawn from first."""

    piece: Piece
    alone: Alone
    photos: list[SelectedPhoto]

    @property
    def name(self) -> str:
        return self.piece.name


def every(scene: Scene, photos: Sequence[SelectedPhoto]) -> list[PieceShown]:
    """Each piece with its real photos among `photos`, a picture's; a piece none of them shows
    has one of the ad's. Empty when no page was joined."""
    job = scene.job
    pieces = joined_pages.pieces_of(job.product)
    if not pieces:
        return []
    real = {item.number for item in as_the_product.real_photos(job)}
    own = [photo for photo in photos if _of_the_product(photo, real)]
    # A page view is cut to one side; the photo the picture was drawn from comes first.
    own.sort(key=lambda photo: photo.page_view)
    spare = {
        each.piece: each.item
        for each in as_the_product.piece_photos(
            job, job.product_photos, leave_out=scene_references.excluded(scene)
        )
    }
    shown = []
    for piece in pieces:
        sent = [photo for photo in own if _piece_name(pieces, photo) == piece.name]
        if not sent and (item := spare.get(piece)) is not None:
            sent = [
                SelectedPhoto(
                    file=as_the_product.sent_as(job, item).file,
                    line="Image 1: " + as_the_product.LINE.replace("ad's product", piece.name, 1),
                    library_number=item.number,
                    original_file=item.file,
                )
            ]
        if sent:
            shown.append(PieceShown(piece, joined_pages.alone(pieces, piece), sent))
    return shown


def _piece_name(pieces: list[Piece], photo: SelectedPhoto) -> str:
    return photo.piece or joined_pages.piece_with(pieces, photo.library_number).name


def _of_the_product(photo: SelectedPhoto, real: set[int]) -> bool:
    return photo.library_number is not None and (
        photo.library_number in real or photo.customer_photo or photo.page_view or bool(photo.piece)
    )


def missing(scene: Scene, photos: Sequence[SelectedPhoto], first: int) -> list[SelectedPhoto]:
    """A real photo of each piece of a joined product that none of `photos` shows, their lines
    numbered from `first`."""
    files = {photo.file for photo in photos}
    left = [one for one in every(scene, photos) if one.photos[0].file not in files]
    return numbered([one.photos[0].model_copy(update={"piece": one.name}) for one in left], first)


def only(
    scene: Scene, shown: Sequence[PieceShown], photos: Sequence[SelectedPhoto]
) -> list[SelectedPhoto]:
    """`photos` with, of the product's real photos, only those of the pieces `shown`, and one of
    each `shown` piece that has none there."""
    real = {item.number for item in as_the_product.real_photos(scene.job)}
    own = [photo for one in shown for photo in one.photos]
    files = {photo.file for photo in own}
    kept = [p for p in photos if not _of_the_product(p, real) or p.file in files]
    return [*(photo for photo in own if photo not in kept), *kept]


def in_picture(
    scene: Scene, key: str, photos: Sequence[SelectedPhoto], *, redrawn_from: str = ""
) -> list[PieceShown]:
    """The pieces the picture `key` shows, each looked for by its own real photo. One that is
    not found is told to the developers; one the finder could not look for counts as shown, and
    so does one the picture `redrawn_from` showed: a redraw that lost it has to fail."""
    from agents.loop import Refused
    from agents.pause import StoppedByPause

    def shows(one: PieceShown) -> bool:
        return any(shown(one, picture) for picture in dict.fromkeys((redrawn_from or key, key)))

    def shown(one: PieceShown, picture: str) -> bool:
        try:
            box = product_redraw.find(
                scene.job,
                picture,
                [one.photos[0].file],
                product_redraw.DRAWN,
                whole=True,
                piece=one.name,
            )
        except Refused, StoppedByPause:
            raise
        except Exception as error:
            logger.warning("Scene %s: the %s was not looked for: %s", scene.pk, one.name, error)
            return True
        return box is not None

    all_of_them = every(scene, photos)
    with page_photo_answers(shows, all_of_them) as answers:
        found = list(answers)
    for one, there in zip(all_of_them, found, strict=True):
        if not there:
            notices.post_notice(
                scene.job,
                notices.PIECE_NOT_IN_PICTURE,
                f"Scene {scene.number}: the {one.name} was not found in the picture {key}, so it "
                "got no redraw and no check of its own.",
                Message.Level.INFO,
                scene=scene.number,
            )
    return [one for one, there in zip(all_of_them, found, strict=True) if there]


def shown_in(picture: ProducedItem, photos: Sequence[SelectedPhoto]) -> list[PieceShown]:
    """The pieces a kept picture shows: the ones its check found, else looked for."""
    assert picture.scene is not None
    checked = [each["name"] for each in (picture.ruling or {}).get("pieces", [])]
    if checked:
        return [one for one in every(picture.scene, photos) if one.name in checked]
    if not joined_pages.pieces_of(picture.job.product):
        return []
    return in_picture(picture.scene, picture.file, photos)


def redraw_small(
    scene: Scene, key: str, photos: Sequence[SelectedPhoto], *, source: SelectedPhoto | None
) -> zoom_after_draw.ZoomResult | None:
    """The redraw of a small product right after a drawing (zoom_after_draw): for a shot drawn
    from one photo, `source`; of a joined product, for each piece in turn, on the picture the
    one before left, in every drawn picture. None when neither."""
    pieces = every(scene, photos)
    if not pieces:
        if source is None:
            return None
        return zoom_after_draw.redraw(scene.job, key, source.file, scene=scene.number)
    records = []
    for one in pieces:
        zoomed = zoom_after_draw.redraw(
            scene.job, key, one.photos[0].file, scene=scene.number, alone=one.alone
        )
        key = zoomed.file
        records.append(zoomed.record)
    return zoom_after_draw.ZoomResult(key, {"pieces": records})


def redraw_flagged(
    scene: Scene,
    key: str,
    ruling: dict[str, Any],
    photos: Sequence[SelectedPhoto],
    *,
    recheck: Callable[[str], dict[str, Any]],
    colour: str,
    source: SelectedPhoto | None,
) -> product_redraw.Redrawn:
    """The redraw of a tiny product the check failed (product_redraw.on_product_flag); of a
    joined product, of each failed piece from its own photo."""
    job = scene.job
    if not joined_pages.pieces_of(job.product):
        return product_redraw.on_product_flag(
            job, key, ruling, recheck=recheck, colour=colour, scene=scene.number, source=source
        )
    failed = product_redraw.failed_pieces(ruling)
    return _each(
        key,
        ruling,
        [one for one in every(scene, photos) if one.name in failed] if failed else [],
        lambda one, file, last: product_redraw.on_product_flag(
            job,
            file,
            last,
            recheck=recheck,
            colour=colour,
            scene=scene.number,
            source=one.photos[0],
            alone=one.alone,
        ),
    )


def redraw_asked(
    scene: Scene,
    key: str,
    ruling: dict[str, Any],
    photos: Sequence[SelectedPhoto],
    *,
    of: Sequence[Piece],
    recheck: Callable[[str], dict[str, Any]],
    colour: str,
    words: str,
    source: SelectedPhoto | None,
) -> product_redraw.Redrawn:
    """The product redraw the Producer asked for (product_redraw.redraw_product); of a joined
    product, of the pieces `of`, each from its own photo."""
    job = scene.job
    if not joined_pages.pieces_of(job.product):
        return product_redraw.redraw_product(
            job,
            key,
            ruling,
            recheck=recheck,
            colour=colour,
            words=words,
            scene=scene.number,
            source=source,
        )
    return _each(
        key,
        ruling,
        [one for one in every(scene, photos) if one.piece in of],
        lambda one, file, last: product_redraw.redraw_product(
            job,
            file,
            last,
            recheck=recheck,
            colour=colour,
            words=words,
            scene=scene.number,
            source=one.photos[0],
            alone=one.alone,
        ),
    )


def _each(
    key: str,
    ruling: dict[str, Any],
    pieces: list[PieceShown],
    redraw: Callable[[PieceShown, str, dict[str, Any]], product_redraw.Redrawn],
) -> product_redraw.Redrawn:
    """`redraw` for each piece, on the picture and ruling the one before left. The record is
    the last piece's that was redrawn, else the last tried, with every piece's own under
    `pieces` and all their lines."""
    file, last = key, ruling
    records: list[dict[str, Any]] = []
    for one in pieces:
        made = redraw(one, file, last)
        file, last = made.file, made.ruling
        if made.record is not None:
            line = one.alone.said(made.line)
            records.append({**made.record, **({"line": line} if line else {})})
    if not records:
        return product_redraw.Redrawn(file, last)
    kept = [each for each in records if "skipped" not in each]
    lines = " ".join(each["line"] for each in records if each.get("line"))
    record = {**(kept or records)[-1], "first_file": key, "first_ruling": ruling}
    if lines:
        record["line"] = lines
    return product_redraw.Redrawn(file, last, {**record, "pieces": records})


def meant(scene: Scene, words: str, ruling: dict[str, Any] | None) -> list[Piece]:
    """The pieces of a joined product a fix is about: the one the picture's check failed,
    unless `words` name only others by their full names; the ones named when it failed several
    or none; else every failed one."""
    pieces = joined_pages.pieces_of(scene.job.product)
    left, named = words.casefold(), []
    # The longest first, so a name inside another's is not read there too.
    for piece in sorted(pieces, key=lambda each: -len(each.name)):
        left, times = re.subn(rf"(?<!\w){re.escape(piece.name.casefold())}(?!\w)", " ", left)
        if times:
            named.append(piece)
    names = product_redraw.failed_pieces(ruling)
    failed = [piece for piece in pieces if piece.name in names]
    if len(failed) == 1 and (not named or failed[0] in named):
        return failed
    return [piece for piece in pieces if piece in named] or failed
