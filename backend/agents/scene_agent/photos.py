"""Selected drawing inputs and the evidence inherited by an edited picture."""

import re

from pydantic import BaseModel, Field, field_validator

from chat.models import Message
from jobs import as_the_product, notices, owner_parts
from jobs.models import ProducedItem

# The picture model takes 16 pictures at most: the picture being edited, then the photos.
MOST_EDIT_PHOTOS = 15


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

    @field_validator("library_number", mode="before")
    @classmethod
    def _old_shared_number(cls, value: object) -> object:
        return None if value == "" else value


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
    current = picture
    while True:
        seen.add(current.pk)
        record = current.sent or {}
        # A new draw chooses views afresh. An ancestry check needs the ones actually sent.
        chain.append(
            [
                photo
                for photo in map(SelectedPhoto.model_validate, record.get("photos", []))
                if include_page_views or not photo.page_view
            ]
        )
        source = record.get("edited_from")
        if not source:
            break
        previous = ProducedItem.objects.filter(
            pk=source, scene_id=picture.scene_id, kind=ProducedItem.Kind.STARTING_PICTURE
        ).first()
        problem = (
            f"source picture {source} could not be found in this scene"
            if previous is None
            else f"the edit chain repeats picture {source}"
            if previous.pk in seen
            else ""
        )
        if problem:
            notices.post_notice(
                picture.job,
                notices.PICTURE_EVIDENCE_INCOMPLETE,
                f"Starting picture {picture.pk}: {problem}; only the evidence photos "
                "found in the edit chain were kept.",
                Message.Level.PROBLEM,
            )
            break
        assert previous is not None
        current = previous
    if len(chain) == 1 and adding is None and not (picture.sent or {}).get("edited_from"):
        return chain[0]
    # Dict replacement keeps the first position while taking the newest photo. Shared
    # person/room pictures have no library number and are identified by their file.
    kept: dict[int | str, SelectedPhoto] = {}
    for photos in [*reversed(chain), adding or []]:
        for photo in photos:
            key = photo.library_number if photo.library_number is not None else photo.file
            kept[key] = photo
    return _numbered(list(kept.values()), 1)


def edit_photos(
    picture: ProducedItem,
    evidence: list[SelectedPhoto],
    *,
    adding: list[SelectedPhoto] | None = None,
    making: str,
) -> list[SelectedPhoto]:
    """The product photos sent with an edit of `picture`, numbered from Image 2 after the
    picture itself: the library photos of its `evidence` (from `evidence_photos`, with the
    edit's own `adding` photos in it). The shared room/person picture is left out, as image
    1 already shows it. Past the picture model's cap, the oldest earlier photos are left
    out, with a developer notice naming what was being made (`making`)."""
    assert picture.scene is not None
    # `adding` is capped by the picks rule (make_picture), so only earlier photos are cut.
    own = {photo.library_number for photo in adding or []}
    photos = [photo for photo in evidence if photo.library_number is not None]
    earlier = [photo for photo in photos if photo.library_number not in own]
    dropped = earlier[: max(0, len(photos) - MOST_EDIT_PHOTOS)]
    if dropped:
        photos = [photo for photo in photos if photo not in dropped]
        notices.post_notice(
            picture.job,
            notices.TOO_MANY_PICTURES,
            f"Scene {picture.scene.number}'s {making} from starting picture {picture.pk}: "
            f"earlier library photos {', '.join(str(p.library_number) for p in dropped)} were "
            f"left out, as the picture model takes {MOST_EDIT_PHOTOS} photos at most.",
            Message.Level.PROBLEM,
        )
    return _numbered(photos, 2)


def _numbered(photos: list[SelectedPhoto], first: int) -> list[SelectedPhoto]:
    return [
        photo.model_copy(update={"line": re.sub(r"^Image \d+\b", f"Image {number}", photo.line)})
        for number, photo in enumerate(photos, first)
    ]


def one_photo(picture: ProducedItem) -> SelectedPhoto | None:
    """Prototype fix 9: the ONE shop photo a picture was made from, for its check: the photo a
    part fix was told to use, else the photo a product shot was drawn from (`form.start_from`),
    following part fixes and edits back. None for a picture not drawn from one photo."""
    drawn = one_photo_sent(picture)
    return None if drawn is None else drawn[0]


def one_photo_sent(picture: ProducedItem) -> list[SelectedPhoto] | None:
    """Prototype fix 9: the product photos a one-photo picture was made from, its one photo
    first, then what its draw sent beside it (the colour-only photo); page views left out.
    None for a picture not drawn from one photo."""
    if picture.scene_id is None:
        return None
    seen: set[int] = set()
    current: ProducedItem | None = picture
    while current is not None and current.pk not in seen:
        seen.add(current.pk)
        record = current.sent or {}
        fixed = record.get("part_fix") or {}
        if isinstance(fixed, dict) and fixed.get("check_photo"):
            return [SelectedPhoto.model_validate(fixed["check_photo"])]
        number = (record.get("form") or {}).get("start_from")
        if number is not None:
            sent = [
                photo
                for photo in map(SelectedPhoto.model_validate, record.get("photos", []))
                if photo.library_number is not None and not photo.page_view
            ]
            start = [photo for photo in sent if photo.library_number == number]
            if start:
                return [*start[:1], *(p for p in sent if p.library_number != number)]
        source = record.get("redrawn_from") or record.get("edited_from")
        if not source:
            return None
        current = ProducedItem.objects.filter(
            pk=source, scene_id=picture.scene_id, kind=ProducedItem.Kind.STARTING_PICTURE
        ).first()
    return None


def one_photo_evidence(
    picture: ProducedItem, evidence: list[SelectedPhoto], *, keep: set[int]
) -> list[SelectedPhoto] | None:
    """Prototype fix 9: the photos an edit (or end picture) of a one-photo picture sends: its
    one photo (and the draw's colour-only photo) as the only product photos, then the rest of
    `evidence` that is not a real product photo (people, place, the owner part's picture, and
    the library numbers in `keep`). None for a picture not drawn from one photo."""
    drawn = one_photo_sent(picture)
    if drawn is None:
        return None
    assert picture.scene is not None
    real = {item.number for item in as_the_product.real_photos(picture.scene.job)}
    part = owner_parts.part_picture(picture.scene)
    if part is not None:
        keep = keep | {part.number}
    taken = {photo.library_number for photo in drawn}
    return [
        *drawn,
        *(
            photo
            for photo in evidence
            if photo.library_number not in taken
            and (
                photo.library_number is None
                or photo.library_number in keep
                or photo.library_number not in real
            )
        ),
    ]


def check_photos(picture: ProducedItem, evidence: list[SelectedPhoto]) -> list[SelectedPhoto]:
    """What the check of `picture` (or of a picture made from it) is shown: its one photo when
    it was drawn from one, else `evidence` as before."""
    one = one_photo(picture)
    return [one] if one is not None else evidence
