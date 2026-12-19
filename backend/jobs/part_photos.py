"""One real photo to guide a repair of a drawn product part."""

from pydantic import BaseModel, StrictInt

from chat.models import Attachment, Message
from gateway.gateway import call_model
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import as_the_product, cut_and_send, notices, real_pictures
from .job_locks import LIBRARY_LOCK, PART_PHOTO_PICK_LOCK, one_at_a_time
from .library import LibraryEntry, OwnerPhoto, PictureLabel, add_to_library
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


class _Answer(BaseModel):
    number: StrictInt | None


def pick(
    job: Job, picture: str, part: str, owner_message: Message | None = None
) -> LibraryEntry | None:
    """Return the reference's library number and the exact file sent for the pick."""
    from agents.pause import StoppedByPause

    attached = _attached_photos(job, owner_message)
    if len(attached) == 1:
        return attached[0]
    photos = {photo.number: photo for photo in attached or _shop_photos(job)}
    if not photos:
        notices.post_once(job, notices.PART_PHOTO_NOT_FOUND, "No real photos for the part pick.")
        return None

    message_id = owner_message.pk if attached and owner_message is not None else None
    handoff = _Selection(
        picture=picture, part=part.strip(), owner_message=message_id, numbers=list(photos)
    )
    try:
        number, file = _ask(job, handoff, photos)
    except StoppedByPause:
        raise
    except Exception:
        notices.post_once(
            job,
            notices.PART_PHOTO_PICK_FAILED,
            f"Part photo pick could not answer for {part!r} in {picture}.",
        )
        return None

    if number is None:
        notices.post_once(
            job, notices.PART_PHOTO_NOT_FOUND, f"No real photo showed {part!r} from this side."
        )
        return None
    selected = photos.get(number)
    if selected is None or file is None:
        notices.post_once(
            job,
            notices.PART_PHOTO_PICK_FAILED,
            f"Part photo pick named library photo {number}, outside its candidates.",
        )
        return None
    return selected.model_copy(update={"file": file})


def _shop_photos(job: Job) -> list[LibraryEntry]:
    colour = cut_and_send.ad_colour(job)
    return [
        photo.model_copy(update={"file": as_the_product.sent_as(job, photo).file})
        for photo in real_pictures.real_pictures(job)
        if not colour or photo.colour in (colour, "none", "")
    ]


def _ask(
    job: Job, handoff: _Selection, photos: dict[int, LibraryEntry]
) -> tuple[int | None, str | None]:
    key = f"{job.pk}:{handoff.picture}:{handoff.owner_message}:{handoff.part}"
    with one_at_a_time(PART_PHOTO_PICK_LOCK, key):
        earlier = job.model_calls.filter(
            purpose=PURPOSE,
            handoff__picture=handoff.picture,
            handoff__part=handoff.part,
            handoff__owner_message=handoff.owner_message,
        ).first()
        if earlier is not None:
            if earlier.outcome != ModelCall.Outcome.SUCCEEDED or not earlier.output:
                raise ValueError("the earlier pick could not be confirmed")
            number = _Answer.model_validate(earlier.output).number
            label = LIBRARY_LABEL.format(number=number)
            shown = next(
                (image["key"] for image in earlier.images if image["label"] == label), None
            )
            return number, shown
        number = call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=handoff,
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
        item = photos.get(number) if number is not None else None
        return number, item.file if item is not None else None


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
    source = OwnerPhoto(original=file)
    return in_the_library(job, source, file) or add_to_library(
        job,
        file,
        PictureLabel(
            kind="content", side="none", alone="no", colour="none", label=OWNER_PHOTO_LABEL
        ),
        source,
        check_on_screen=False,
    )
