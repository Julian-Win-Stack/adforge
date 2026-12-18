"""A customer's picture with a face, kept as a shot (spec #1806 Piece 11; prototype).

Only the face changes: a face-swap model puts the cast member's face into the customer's
picture, and the hair, head outline, body, product and place stay the picture's own pixels.
After the first swap for a cast member, their portrait is drawn again from the swapped
picture, so every shot drawn after it shows the same face and hair. A second customer's
picture for the same cast member is swapped from that new portrait, and its whole head is
then redrawn as the portrait by the draw-around words."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from django.db import transaction
from django.db.models import QuerySet

from gateway.gateway import edit_picture, swap_face
from gateway.models import ModelCall

from . import cast as ad_cast
from .draw_around import PORTRAIT_FROM_SWAP, PORTRAIT_FROM_SWAP_SIZE
from .job_locks import FACE_SWAP_LOCK, LIBRARY_LOCK, one_at_a_time
from .library import FaceSwapped, LibraryEntry, PictureLabel, add_to_library, entry
from .models import Job, ProducedItem, SceneStep

if TYPE_CHECKING:
    from agents.models import ToolCall

SWAP_PURPOSE = "swap_customer_face"
PORTRAIT_PURPOSE = "draw_person_from_swap"


@dataclass(frozen=True)
class Faced:
    """What draw-around lays and how it treats the face.

    `how` is "first" (this picture gave the person their look: laid as swapped, nothing inside
    it redrawn), "same" (this picture gave the person their current look before, as on a
    redo: the same), or "again" (another customer's picture: laid as swapped from the current
    portrait, whose whole head the draw-around words redraw as the portrait)."""

    file: str
    how: Literal["first", "same", "again"]
    portrait: ProducedItem
    new_portrait: ProducedItem | None = None


def _succeeded(job: Job, purpose: str) -> QuerySet[ModelCall]:
    return job.model_calls.filter(purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED)


def drawn_from(job: Job, portrait_file: str) -> str | None:
    """The swapped picture the portrait at `portrait_file` was drawn from; None when it was
    not drawn from one."""
    call = _succeeded(job, PORTRAIT_PURPOSE).filter(output__file=portrait_file).last()
    return None if call is None else str(call.handoff["pictures"][0])


def swapped(job: Job, original: LibraryEntry, portrait_file: str) -> LibraryEntry:
    """`original` with its face changed to the face in `portrait_file`: a library version,
    made once per picture and portrait (a swap paid for before a restart is kept)."""
    source = FaceSwapped(of=original.number, portrait=portrait_file)
    with one_at_a_time(FACE_SWAP_LOCK, f"{job.product_id}:{original.number}"):
        row = job.product.library.filter(source=source.model_dump()).order_by("number").first()
        if row is not None:
            return entry(row)
        paid = (
            _succeeded(job, SWAP_PURPOSE)
            .filter(handoff__picture=original.file, handoff__face=portrait_file)
            .last()
        )
        file = (
            str((paid.output or {})["file"])
            if paid is not None
            else swap_face(job=job, purpose=SWAP_PURPOSE, face=portrait_file, picture=original.file)
        )
        label = PictureLabel.model_validate(
            original.model_dump(include=set(PictureLabel.model_fields))
        )
        with one_at_a_time(LIBRARY_LOCK, str(job.product_id)):
            return add_to_library(job, file, label, source)


def portrait_from(job: Job, person: str, swapped_file: str) -> ProducedItem:
    """`person`'s portrait drawn again from the swapped picture at `swapped_file`, kept as
    their portrait from now on (a drawing paid for before a restart is kept)."""
    paid = _succeeded(job, PORTRAIT_PURPOSE).filter(handoff__pictures__0=swapped_file).last()
    file = (
        str((paid.output or {})["file"])
        if paid is not None
        else edit_picture(
            job=job,
            purpose=PORTRAIT_PURPOSE,
            prompt=PORTRAIT_FROM_SWAP,
            pictures=[swapped_file],
            size=PORTRAIT_FROM_SWAP_SIZE,
        )
    )
    from .work import keep_cast_portrait

    with transaction.atomic():
        locked = Job.with_dropped.select_for_update().get(pk=job.pk)
        now = ad_cast.portrait(locked, person)
        if now is not None and now.file == file:
            return now
        return keep_cast_portrait(locked, person, file)


def for_draw_around(job: Job, original: LibraryEntry, person: str) -> Faced | None:
    """The customer's picture `original` ready to lay for `person`; None when `person` has
    no portrait yet."""
    portrait = ad_cast.portrait(job, person)
    if portrait is None:
        return None
    behind = drawn_from(job, portrait.file)
    if behind is not None:
        own = job.product.library.filter(
            file=behind, source__came_from="face_swapped", source__of=original.number
        ).first()
        if own is not None:
            return Faced(behind, "same", portrait)
        made = swapped(job, original, portrait.file)
        return Faced(made.file, "again", portrait)
    made = swapped(job, original, portrait.file)
    new = portrait_from(job, person, made.file)
    return Faced(made.file, "first", portrait, new)


def told(faced: Faced, person: str, number: int, swapped_number: int | None) -> str:
    """What the answer says about the face."""
    item = f" (library item {swapped_number})" if swapped_number is not None else ""
    if faced.how == "first":
        return (
            f"Code changed only the customer's face in library item {number} to {person}'s"
            f"{item}; hair, body and product stay as photographed. Then it drew {person}'s "
            f"portrait again from that picture: from now on {person} is drawn with that face "
            "and hair."
        )
    if faced.how == "same":
        return f"Code laid library item {number} with the face changed to {person}'s{item}."
    return (
        f"Code changed the customer's face in library item {number} to {person}'s{item} and "
        f"asked the picture model to redraw the head as {person}'s portrait: face, hair and "
        "skin."
    )


def after_new_look(call: ToolCall, step: SceneStep, person: str, portrait: ProducedItem) -> None:
    """Show `person`'s new portrait in the chat and the library, and record it as the one the
    scene's picture was made with: the picture shows that face and hair."""
    from agents.producer_person import _cast_member, _show_cast_portrait

    job = step.scene.job
    _show_cast_portrait(call, job, _cast_member(job, person), portrait)
    choices = dict(step.plan_choices or {})
    if isinstance(choices.get("cast_portraits"), dict):
        choices["cast_portraits"] = {**choices["cast_portraits"], person: portrait.file}
        SceneStep.objects.filter(pk=step.pk).update(plan_choices=choices)


def changes_the_look(job: Job, number: int) -> bool:
    """Whether laying library picture `number` around a cast member changes their look: a
    customer's picture with a face (for Piece 9's order in one draw_product_shots call: such
    scenes are made first, then the others, which read the new portrait)."""
    from . import as_the_product, library_items

    item = next((each for each in library_items.originals(job) if each.number == number), None)
    return (
        item is not None
        and library_items.from_customer(item)
        and as_the_product.has_face(job, item)
    )
