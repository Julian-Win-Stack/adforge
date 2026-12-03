"""Draw a picture from the Producer's prompt and any library or chat references.

When there is a product library, check and label the picture before adding it as a new item.
Library references use their product-only versions where applicable. Chat references are sent
whole. A chat without a library can still make a picture."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from chat.models import Session
from gateway.catalog import DRAW_SIZE
from gateway.gateway import EDIT_SIZE, draw_picture, edit_picture
from gateway.models import ModelCall
from gateway.types import PictureQuality

from .cut_out import Unchecked, check_made_picture
from .job_locks import LIBRARY_LOCK, one_job_at_a_time
from .library import LibraryEntry, Made, add_to_library, entry
from .library_items import label_photo
from .models import Job
from .product_only import to_send

PURPOSE = "make_picture"


class PictureNotMade(Exception):
    """The picture made can't go in the library: why, in plain words."""


@dataclass(frozen=True)
class MadePicture:
    file: str
    item: LibraryEntry | None = None


def make_picture(
    session: Session,
    *,
    job: Job | None,
    prompt: str,
    references: list[LibraryEntry],
    chat_pictures: Sequence[tuple[int, str]],
    chat_ancestry: Sequence[int],
    label: str,
    paid_under: int,
    quality: PictureQuality,
    on_drawing: Callable[[str], None] | None = None,
) -> MadePicture:
    """Draw the picture, then keep a checked library item when `job` has a library.

    Made again under the same producer call (`paid_under`, its id), as after a worker
    stopped, it pays for nothing twice: the picture already drawn is reused, its check and
    label answered from their records, and the item already stored handed back."""
    library = [to_send(job, reference) for reference in references] if job is not None else []
    sent = [(reference.file, reference.label) for reference in library]
    sent.extend((file, f"Chat picture {number}") for number, file in chat_pictures)
    pictures = [file for file, _ in sent]
    file = _paid_for(session, prompt, pictures, paid_under)
    if file is None:
        if on_drawing is not None:
            on_drawing(EDIT_SIZE if pictures else DRAW_SIZE)
        file = _drawn(job, prompt, pictures, quality=quality)
    if job is None:
        return MadePicture(file)
    said = check_made_picture(
        job,
        file,
        sent,
        asked=prompt,
        label=label,
    )
    if isinstance(said, Unchecked):
        raise PictureNotMade(f"its check couldn't be made ({said.why})")
    if said is not None:
        raise PictureNotMade(f"it failed its check: {said}")
    fields = label_photo(
        job,
        file,
        file,
        label,
        named="the picture the producer made",
        then="It can be made again.",
    )
    if fields is None:
        raise PictureNotMade("saying what it shows for the library failed")
    reference_numbers = [reference.number for reference in references]
    source = Made(
        references=list(dict.fromkeys((*reference_numbers, *chat_ancestry))),
        chat_pictures=[number for number, _ in chat_pictures],
    )
    with one_job_at_a_time(LIBRARY_LOCK, job):
        stored = job.product.library.filter(source=source.model_dump(), file=file).first()
        if stored is not None:
            return MadePicture(file, entry(stored))
        item = add_to_library(job, file, fields.model_copy(update={"label": label}), source)
    return MadePicture(file, item)


def _paid_for(session: Session, prompt: str, pictures: list[str], paid_under: int) -> str | None:
    """The picture already drawn for `prompt` with `pictures` under the producer call
    `paid_under`, if one was."""
    handoff = {"prompt": prompt, "pictures": pictures} if pictures else {"prompt": prompt}
    call = (
        session.model_calls.filter(
            purpose=PURPOSE,
            outcome=ModelCall.Outcome.SUCCEEDED,
            tool_call_id=paid_under,
            # Quality is recorded on new attempts. The same tool still owns its paid
            # result if it was recorded earlier or the chat has since gained a product.
            handoff__in=(handoff, handoff | {"quality": "high"}, handoff | {"quality": "medium"}),
        )
        .order_by("id")
        .last()
    )
    return None if call is None or call.output is None else str(call.output["file"])


def _drawn(job: Job | None, prompt: str, pictures: list[str], *, quality: PictureQuality) -> str:
    """A new picture drawn from `prompt`: made from `pictures` when it has any, else drawn
    from the words alone."""
    if pictures:
        return edit_picture(
            job=job, purpose=PURPOSE, prompt=prompt, pictures=pictures, quality=quality
        )
    return draw_picture(job=job, purpose=PURPOSE, prompt=prompt, quality=quality)
