"""Selected drawing inputs and the evidence inherited by an edited picture."""

import re
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError, field_validator

from chat.models import Message
from jobs import as_the_product, joined_pages, library_items, notices, owner_parts
from jobs.models import ProducedItem, Scene

# The picture model takes 16 pictures at most: the picture being edited, then the photos.
MOST_EDIT_PHOTOS = 15
REPLACEMENT_PHOTO = "replacement_photo"
ONE_PHOTO_LINE = "Image 1: the shop's real photo of the product."
CUSTOMER_PHOTO_LINE = "Image 1: a customer's photo of the product."
COLOUR_PHOTO_LINE = (
    "The same product in the ad's colour, {colour}. Take only its colour from this photo."
)


class SelectedPhoto(BaseModel):
    file: str
    line: str
    # The shared person/room picture is a produced picture, not a library item.
    library_number: int | None = None
    original_file: str | None = None
    scene_picture: int | None = Field(default=None, exclude_if=lambda value: value is None)
    # A view of the product off its page that code added beside the agent's picks
    # (page_views); left out of stored records when false, as before views existed.
    page_view: bool = Field(default=False, exclude_if=lambda value: not value)
    # A view the side picker chose (#525): the side it named and its line on what the crop
    # shows; none for a view of the every-alone fallback, labelled from the library alone.
    side: str | None = Field(default=None, exclude_if=lambda value: value is None)
    shows: str | None = Field(default=None, exclude_if=lambda value: value is None)
    whole_shop_model: bool = Field(default=False, exclude_if=lambda value: not value)
    customer_photo: bool = Field(default=False, exclude_if=lambda value: not value)
    # The piece of a joined product (jobs.joined_pages) this photo shows, for one code sent
    # beside a one-photo shot's own photo.
    piece: str = Field(default="", exclude_if=lambda value: not value)

    @field_validator("library_number", mode="before")
    @classmethod
    def _old_shared_number(cls, value: object) -> object:
        return None if value == "" else value


@dataclass(frozen=True)
class ShotPhoto:
    source: SelectedPhoto
    colour: SelectedPhoto | None
    replaced: bool = False
    # Of a joined product, the photos of its other pieces the shot was drawn from.
    pieces: tuple[SelectedPhoto, ...] = ()

    @property
    def checked_with(self) -> list[SelectedPhoto]:
        """The product photos the shot's picture is checked against."""
        return [self.source, *self.pieces]


def one_photo(picture: ProducedItem) -> ShotPhoto | None:
    """Read the exact photo sent for a one-photo draw through its later picture changes."""
    if picture.scene_id is None:
        return None
    seen: set[int] = set()
    replacement: SelectedPhoto | None = None
    beside: tuple[SelectedPhoto, ...] = ()
    current: ProducedItem | None = picture
    while current is not None:
        seen.add(current.pk)
        saved = _saved_record(current)
        fix = saved.get("part_fix")
        if replacement is None and isinstance(fix, dict) and fix.get("check_photo"):
            try:
                replacement = SelectedPhoto.model_validate(fix["check_photo"])
                beside = tuple(photo for photo in _saved_photos(current, saved) if photo.piece)
            except ValidationError:
                _incomplete(current, "the saved repair photo is invalid")
        form = saved.get("form")
        if form is not None and not isinstance(form, dict):
            _incomplete(current, "the saved draw form is invalid")
        number = form.get("start_from") if isinstance(form, dict) else None
        if (
            current.kind == ProducedItem.Kind.STARTING_PICTURE
            and number is not None
            and not saved.get("redrawn_from")
        ):
            if (source_number := _positive_id(number)) is None:
                _incomplete(current, "the saved source photo number is invalid")
            else:
                photos = _saved_photos(current, saved)
                source = next(
                    (
                        photo
                        for photo in photos
                        if photo.library_number == source_number
                        and (photo.customer_photo or photo.line == ONE_PHOTO_LINE)
                    ),
                    None,
                )
                if source is not None:
                    prefix, suffix = COLOUR_PHOTO_LINE.split("{colour}")
                    colour = next(
                        (
                            photo
                            for photo in photos
                            if photo.line.startswith(f"Image 2: {prefix}")
                            and photo.line.endswith(suffix)
                        ),
                        None,
                    )
                    chosen = replacement or source
                    assert isinstance(form, dict)
                    if colour is not None and colour.file == chosen.file:
                        colour = None
                    return ShotPhoto(
                        chosen,
                        colour,
                        replacement is not None or bool(form.get(REPLACEMENT_PHOTO)),
                        _other_pieces(current, source, photos, chosen),
                    )
                # Older multi-photo shots sometimes named a starting photo too.
        if current.kind == ProducedItem.Kind.END_PICTURE and current.made_from_id:
            saved = {**saved, "made_from": current.made_from_id}
        current = _previous_picture(
            current, saved, seen, "made_from", "redrawn_from", "edited_from"
        )
    if replacement is None:
        return None
    return ShotPhoto(replacement, None, replaced=True, pieces=beside)


def _other_pieces(
    picture: ProducedItem, source: SelectedPhoto, photos: list[SelectedPhoto], chosen: SelectedPhoto
) -> tuple[SelectedPhoto, ...]:
    """The photos of a joined product's pieces `chosen` doesn't show, when the shot was drawn
    from a photo of each."""
    sent = [photo for photo in photos if photo.piece]
    if not sent:
        return ()
    product = picture.job.product
    return tuple(
        photo
        for photo in [source, *sent]
        if not joined_pages.same_piece(product, photo.library_number, chosen.library_number)
    )


def record_customer_source(scene: Scene, source: SelectedPhoto) -> None:
    """Record a one-photo draw from a customer reference and its available shop alternative."""
    if not source.customer_photo:
        return
    same_side = source.side not in (None, "", "none") and any(
        item.side == source.side and library_items.is_original_shop_photo(item)
        for item in library_items.originals(scene.job)
    )
    notices.post_notice(
        scene.job,
        notices.CUSTOMER_PHOTO_DRAWN_FROM,
        f"Scene {scene.number} drew from customer photo {source.library_number}. "
        "A shop photo with the same side and a usable option exists: "
        f"{'yes' if same_side else 'no'}.",
        Message.Level.INFO,
        scene=scene.number,
    )


def _positive_id(raw: object) -> int | None:
    if isinstance(raw, str) and len(raw) <= 19 and raw.isascii() and raw.isdecimal():
        raw = int(raw)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and 0 < raw < 2**63 else None


def _incomplete(picture: ProducedItem, problem: str) -> None:
    notices.post_once(
        picture.job,
        notices.PICTURE_EVIDENCE_INCOMPLETE,
        f"Starting picture {picture.pk}: {problem}; only the evidence photos "
        "found in the edit chain were kept.",
    )


def _saved_record(picture: ProducedItem) -> dict[str, object]:
    record = picture.sent
    if record is None:
        return {}
    if not isinstance(record, dict):
        _incomplete(picture, "the saved evidence record is invalid")
        return {}
    return record


def _saved_photos(picture: ProducedItem, record: dict[str, object]) -> list[SelectedPhoto]:
    rows = record.get("photos", [])
    if not isinstance(rows, list):
        _incomplete(picture, "the saved photo list is invalid")
        return []
    photos = []
    for row in rows:
        try:
            photo = SelectedPhoto.model_validate(row)
        except ValidationError:
            _incomplete(picture, "a saved photo in the evidence list is invalid")
            continue
        if not photo.file:
            _incomplete(picture, "a saved photo in the evidence list has no file")
            continue
        photos.append(photo)
    return photos


def _previous_picture(
    picture: ProducedItem, record: dict[str, object], seen: set[int], *fields: str
) -> ProducedItem | None:
    if (scene_id := picture.scene_id) is None:
        return None
    for field in fields:
        raw = record.get(field)
        if raw is None or raw == "":
            continue
        source = _positive_id(raw)
        if source is None:
            _incomplete(picture, f"the saved {field} picture number is invalid")
            continue
        if source in seen:
            _incomplete(picture, f"the edit chain repeats picture {source}")
            continue
        previous = ProducedItem.objects.filter(
            pk=source, scene_id=scene_id, kind=ProducedItem.Kind.STARTING_PICTURE
        ).first()
        if previous is not None:
            return previous
        _incomplete(picture, f"source picture {source} could not be found in this scene")
    return None


def check_photos(picture: ProducedItem) -> list[SelectedPhoto]:
    """Use the saved photo for a one-photo check and ancestry evidence for other pictures."""
    shot = one_photo(picture)
    return shot.checked_with if shot is not None else evidence_photos(picture)


def evidence_photos(
    picture: ProducedItem,
    *,
    adding: list[SelectedPhoto] | None = None,
    include_page_views: bool = False,
) -> list[SelectedPhoto]:
    """Oldest first, with each library item's newest file and line in its first position.

    `adding` is the current edit's inputs, before that picture has been saved. Stored
    `photos` are the reference inputs sent to the picture model. The logo close-up is kept
    separately in the picture's `logo` record because it is not evidence.
    """
    assert picture.scene_id is not None
    chain: list[list[SelectedPhoto]] = []
    seen: set[int] = set()
    current: ProducedItem | None = picture
    initial = _saved_record(picture)
    while current is not None:
        seen.add(current.pk)
        record = initial if current is picture else _saved_record(current)
        # A new draw chooses views afresh. An ancestry check needs the ones actually sent.
        chain.append(
            [
                photo
                for photo in _saved_photos(current, record)
                if include_page_views or not photo.page_view
            ]
        )
        current = _previous_picture(current, record, seen, "edited_from")
    if len(chain) == 1 and adding is None and not initial.get("edited_from"):
        return chain[0]
    # Dict replacement keeps the first position while taking the newest photo. Shared
    # person/room pictures have no library number and are identified by their file.
    kept: dict[int | str, SelectedPhoto] = {}
    for photos in [*reversed(chain), adding or []]:
        for photo in photos:
            key = photo.library_number if photo.library_number is not None else photo.file
            kept[key] = photo
    return numbered(list(kept.values()), 1)


def edit_photos(
    picture: ProducedItem,
    evidence: list[SelectedPhoto],
    *,
    adding: list[SelectedPhoto] | None = None,
    making: str,
    shot: ShotPhoto | None = None,
    carried: frozenset[int] = frozenset(),
) -> list[SelectedPhoto]:
    """Number edit references from Image 2, following the picture itself.

    Keep the one-photo draw's product references and non-product evidence. Other pictures
    keep the library photos from the edit chain. Prefer current references to earlier ones
    when the request reaches the picture model's cap.
    """
    assert picture.scene is not None
    # `adding` is capped by the picks rule (make_picture), so only earlier photos are cut.
    own = {photo.library_number for photo in adding or []}
    required: list[SelectedPhoto] = []
    if shot is None:
        photos = [photo for photo in evidence if photo.library_number is not None]
    else:
        product_numbers = {item.number for item in as_the_product.real_photos(picture.job)}
        part = owner_parts.part_picture(picture.scene)
        required = [
            shot.source,
            *([shot.colour] if shot.colour is not None else []),
            *shot.pieces,
        ]
        chosen = {photo.library_number for photo in required}
        own.update(chosen)
        photos = [
            *required,
            *(
                photo
                for photo in evidence
                if not photo.page_view
                and (photo.library_number is None or photo.library_number not in chosen)
                and photo.scene_picture not in carried
                and (
                    photo.library_number not in product_numbers
                    or photo.whole_shop_model
                    or (part is not None and photo.library_number == part.number)
                )
            ),
        ]
    removable = [photo for photo in photos if photo.library_number not in own]
    if shot is not None:
        # The added source and colour slots can fill a request whose current picks already fit.
        removable.extend(
            photo for photo in photos if photo.library_number in own and photo not in required
        )
    over = max(0, len(photos) + len(carried) - MOST_EDIT_PHOTOS)
    dropped = removable[:over]
    if over and (pieces := joined_pages.pieces_of(picture.job.product)):
        # Every piece keeps one real photo before any piece sends a second.
        removable += [each for each in photos if each not in removable and each not in required]
        left = joined_pages.to_drop(
            pieces,
            {item.number for item in as_the_product.real_photos(picture.job)},
            [photo.library_number for photo in required],
            [photo.library_number for photo in removable],
            over,
        )
        dropped = [removable[at] for at in left]
    if dropped:
        photos = [photo for photo in photos if photo not in dropped]
        if shot is None:
            numbers = ", ".join(str(photo.library_number) for photo in dropped)
            problem = (
                f"earlier library photos {numbers} were left out, "
                f"as the picture model takes {MOST_EDIT_PHOTOS} photos at most."
            )
        else:
            references = ", ".join(
                f"library photo {p.library_number}" if p.library_number is not None else p.file
                for p in dropped
            )
            problem = (
                f"references left out: {references}. The picture model takes "
                f"{MOST_EDIT_PHOTOS} references after the starting picture."
            )
        notices.post_notice(
            picture.job,
            notices.TOO_MANY_PICTURES,
            f"Scene {picture.scene.number}'s {making} from starting picture {picture.pk}: "
            f"{problem}",
            Message.Level.PROBLEM,
        )
    return numbered(photos, 2)


def numbered(photos: list[SelectedPhoto], first: int) -> list[SelectedPhoto]:
    return [
        photo.model_copy(update={"line": re.sub(r"^Image \d+\b", f"Image {number}", photo.line)})
        for number, photo in enumerate(photos, first)
    ]
