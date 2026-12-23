"""One real photo to guide a repair of a drawn product part."""

from typing import Literal

from django.conf import settings
from pydantic import BaseModel, Field, StrictInt

from chat.models import Attachment, Message
from gateway.gateway import call_model
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import as_the_product, cut_and_send, joined_pages, notices, real_pictures
from .job_locks import LIBRARY_LOCK, PART_PHOTO_PICK_LOCK, one_at_a_time
from .library import CustomerPhoto, LibraryEntry, OwnerPhoto, PictureLabel, add_to_library, entry
from .library_items import in_the_library
from .models import Job

PURPOSE = "pick_part_photo"
INSTRUCTIONS = (
    "The first picture is the shot of a video ad. The handoff names a product part that was "
    "drawn wrong in that shot. The following pictures are real photos of the product, marked "
    "with their library numbers. Which ONE photo shows that part most clearly from the same "
    "side as the shot shows it? Answer its library number. Answer null if none shows that "
    "part from that side."
)
SHOT_LABEL = "The shot"
LIBRARY_LABEL = "Library photo {number}"
OWNER_PHOTO_LABEL = "The shop owner's photo attached to their product correction."


class _Selection(Handoff):
    picture: str
    part: str
    owner_message: int | None
    numbers: list[int]
    retry_call: int | None = None
    group: Literal["saved", "customer"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    saved_file: str | None = Field(default=None, exclude_if=lambda value: value is None)
    saved_number: int | None = Field(default=None, exclude_if=lambda value: value is None)

    def around_images(self) -> tuple[str, str | None]:
        # Receipt scope belongs to the saved answer, not to the picture question.
        return self.model_dump_json(
            exclude={"retry_call", "group", "saved_file", "saved_number"}
        ), None


class _Answer(BaseModel):
    number: StrictInt | None


class PickUnavailable(RuntimeError):
    """The picker did not establish whether a suitable photo exists."""


def pick(
    job: Job, picture: str, part: str, owner_message: Message | None = None
) -> LibraryEntry | None:
    """Return the selected photo, if any."""
    try:
        return pick_or_raise(job, picture, part, owner_message)
    except PickUnavailable:
        return None


def pick_or_raise(
    job: Job,
    picture: str,
    part: str,
    owner_message: Message | None = None,
    *,
    retry_call: int | None = None,
    saved: LibraryEntry | None = None,
    piece: joined_pages.Piece | None = None,
) -> LibraryEntry | None:
    """Return the exact selected file, with None reserved for a confirmed no-match. The part
    is on `piece` of a joined product: only photos of it are offered."""
    from agents.pause import StoppedByPause

    try:
        attached = _attached_photos(job, owner_message)
        if len(attached) == 1:
            return attached[0]
        message_id = owner_message.pk if attached and owner_message is not None else None
        selected = _ask(
            job,
            picture,
            f"the {piece.name}: {part.strip()}" if piece is not None else part.strip(),
            message_id,
            attached,
            retry_call,
            saved=None if attached else saved,
            piece=piece,
        )
    except StoppedByPause:
        raise
    except Exception as error:
        notices.post_once(
            job,
            notices.PART_PHOTO_PICK_FAILED,
            f"Part photo pick could not answer for {part!r} in {picture}.",
        )
        raise PickUnavailable from error

    if selected is None:
        notices.post_once(
            job, notices.PART_PHOTO_NOT_FOUND, f"No real photo showed {part!r} from this side."
        )
    elif isinstance(selected.source, CustomerPhoto):
        notices.post_once(
            job,
            notices.CUSTOMER_PHOTO_PART_SOURCE,
            f"Library photo {selected.number}, a customer's photo, showed {part!r} in {picture}.",
        )
    return selected


def _colour_matches(job: Job, photos: list[LibraryEntry]) -> list[LibraryEntry]:
    colour = cut_and_send.ad_colour(job)
    return [photo for photo in photos if not colour or photo.colour in (colour, "none", "")]


def has_customer_fallback(job: Job, saved_number: int) -> bool:
    """Whether checking the saved photo can lead to a different eligible customer photo."""
    return any(
        photo.number != saved_number
        for photo in _colour_matches(job, real_pictures.customer_photos(job))
    )


def _ask(
    job: Job,
    picture: str,
    part: str,
    message_id: int | None,
    attached: list[LibraryEntry],
    retry_call: int | None,
    *,
    saved: LibraryEntry | None,
    piece: joined_pages.Piece | None,
) -> LibraryEntry | None:
    key = f"{job.pk}:{picture}:{message_id}:{part}"
    with one_at_a_time(PART_PHOTO_PICK_LOCK, key):
        handoff = _Selection(
            picture=picture,
            part=part,
            owner_message=message_id,
            numbers=[],
            retry_call=retry_call,
            saved_file=saved.file if saved else None,
            saved_number=saved.number if saved else None,
        )
        if saved is not None:
            picked = _try_group(job, handoff.model_copy(update={"group": "saved"}), [saved], piece)
            if picked is not None:
                return picked
        if (picked := _try_group(job, handoff, attached, piece)) is not None or attached:
            return picked
        if settings.CUSTOMER_PHOTOS:
            return _try_group(job, handoff.model_copy(update={"group": "customer"}), [], piece)
        return None


def _try_group(
    job: Job,
    handoff: _Selection,
    offered: list[LibraryEntry],
    piece: joined_pages.Piece | None,
) -> LibraryEntry | None:
    calls = job.model_calls.filter(
        purpose=PURPOSE,
        handoff__picture=handoff.picture,
        handoff__part=handoff.part,
        handoff__owner_message=handoff.owner_message,
    )
    if handoff.group is None:
        calls = calls.filter(handoff__group__isnull=True)
    else:
        calls = calls.filter(handoff__group=handoff.group)
    if handoff.saved_file is None:
        calls = calls.filter(handoff__saved_file__isnull=True)
    else:
        calls = calls.filter(
            handoff__saved_file=handoff.saved_file, handoff__saved_number=handoff.saved_number
        )
    earlier = calls.order_by("-pk").first()
    if earlier is not None:
        retry_failed = (
            handoff.retry_call is not None
            and earlier.outcome == ModelCall.Outcome.FAILED
            and earlier.handoff.get("retry_call") != handoff.retry_call
        )
        if not retry_failed:
            return _saved_pick(job, earlier)

    if not offered:
        group = (
            real_pictures.customer_photos
            if handoff.group == "customer"
            else real_pictures.real_pictures
        )
        pieces = joined_pages.pieces_of(job.product)
        offered = [
            photo.model_copy(update={"file": as_the_product.sent_as(job, photo).file})
            for photo in _colour_matches(job, group(job))
            if photo.number != handoff.saved_number
            and (piece is None or joined_pages.piece_with(pieces, photo.number) == piece)
        ]
    photos = {photo.number: photo for photo in offered}
    if not photos:
        return None
    number = call_model(
        job=job,
        purpose=PURPOSE,
        instructions=INSTRUCTIONS,
        handoff=handoff.model_copy(update={"numbers": list(photos)}),
        output=_Answer,
        images=[
            Image(SHOT_LABEL, handoff.picture),
            *(
                Image(LIBRARY_LABEL.format(number=number), photo.file)
                for number, photo in photos.items()
            ),
        ],
        single_attempt=True,
        save_intent=True,
    ).number
    return None if number is None else photos[number]


def _saved_pick(job: Job, earlier: ModelCall) -> LibraryEntry | None:
    if earlier.outcome != ModelCall.Outcome.SUCCEEDED or not earlier.output:
        raise ValueError("the earlier pick could not be confirmed")
    number = _Answer.model_validate(earlier.output).number
    if number is None:
        return None
    label = LIBRARY_LABEL.format(number=number)
    shown = next((image["key"] for image in earlier.images if image["label"] == label), None)
    row = job.product.library.filter(number=number).first()
    if shown is None or row is None:
        raise ValueError("the earlier pick did not identify an available candidate")
    item = entry(row)
    if earlier.handoff.get("group") == "customer" and (
        not isinstance(item.source, CustomerPhoto) or item.file != shown
    ):
        raise ValueError("the earlier customer's photo is no longer available")
    return item.model_copy(update={"file": shown})


def _attached_photos(job: Job, message: Message | None) -> list[LibraryEntry]:
    if message is None or message.session_id != job.session_id or message.role != Message.Role.USER:
        return []
    photos = list(
        message.attachments.filter(kind=Attachment.Kind.PICTURE)
        .order_by("position")
        .values_list("file", flat=True)
    )
    if not photos:
        return []
    # Keep the actual uploaded pixels and their library numbers without asking a label model.
    with one_at_a_time(LIBRARY_LOCK, str(job.product_id)):
        return [_keep_attachment(job, file) for file in dict.fromkeys(photos)]


def _keep_attachment(job: Job, file: str) -> LibraryEntry:
    source = OwnerPhoto(original=file, correction_only=True)
    return in_the_library(job, source, file) or add_to_library(
        job,
        file,
        PictureLabel(
            kind="content", side="none", alone="no", colour="none", label=OWNER_PHOTO_LABEL
        ),
        source,
        check_on_screen=False,
    )
