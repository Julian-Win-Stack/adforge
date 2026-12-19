"""Fill person labels for the older library photos ahead of the plan."""

from pydantic import BaseModel

from chat.models import Message
from gateway.gateway import call_model
from gateway.models import ModelCall
from gateway.types import Handoff, Image

from . import notices
from .job_locks import PHOTO_PERSON_LOCK, one_at_a_time
from .library import PERSON_IN_PICTURE_FIELD, LibraryEntry, PersonInPicture
from .models import Job, Product

PURPOSE = "label_photo_person"
PHOTO = "Library photo"


class _Photo(Handoff):
    picture: str


class _Person(BaseModel):
    person: PersonInPicture


def mark(job: Job, item: LibraryEntry) -> None:
    """Use from background preparation. Keep the first verdict for this file."""
    from agents.pause import StoppedByPause

    if item.person:
        return
    with one_at_a_time(PHOTO_PERSON_LOCK, f"{job.product_id}:{item.file}"):
        rows = job.product.library.filter(file=item.file, person="")
        if not rows.exists():
            return
        warnings = Product.objects.values_list("warnings", flat=True).get(pk=job.product_id)
        if any(
            warning.get("kind") == notices.PHOTO_PERSON_CHECK_FAILED.name
            and warning.get("photo_source") == item.file
            for warning in warnings
        ):
            return
        earlier = ModelCall.objects.filter(
            job__product_id=job.product_id, purpose=PURPOSE, handoff__picture=item.file
        ).first()
        try:
            if earlier is None:
                answer = call_model(
                    job=job,
                    purpose=PURPOSE,
                    instructions=PERSON_IN_PICTURE_FIELD,
                    handoff=_Photo(picture=item.file),
                    output=_Person,
                    images=[Image(PHOTO, item.file)],
                    single_attempt=True,
                    save_intent=True,
                )
            elif earlier.outcome == ModelCall.Outcome.SUCCEEDED:
                answer = _Person.model_validate(earlier.output)
            else:
                raise ValueError("The saved check did not answer.")
        except StoppedByPause:
            raise
        except Exception as error:
            notices.post_notice(
                job.product,
                notices.PHOTO_PERSON_CHECK_FAILED,
                f"Library photo {item.number}: the person check failed ({error}).",
                Message.Level.PROBLEM,
                photo_source=item.file,
            )
        else:
            rows.update(person=answer.person)
