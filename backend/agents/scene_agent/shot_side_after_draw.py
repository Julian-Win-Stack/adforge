"""Check which side a one-photo shot shows and recover its optional redraw."""

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, cast, get_args

from django.conf import settings
from django.db import transaction
from django.db.models import Q, QuerySet
from pydantic import BaseModel, Field

from chat.models import Message
from gateway.gateway import call_model, edit_picture
from gateway.models import ModelCall
from gateway.types import Handoff, Image
from jobs import (
    joined_pages,
    library_items,
    notices,
    product_card,
    product_edges,
    real_pictures,
)
from jobs.library import CUSTOMER_PHOTO_SOURCE, Side
from jobs.models import Scene, SceneStep

from .photos import COLOUR_PHOTO_LINE, SelectedPhoto, record_customer_source

logger = logging.getLogger(__name__)
PURPOSE = "shot_side_after_draw"
CHECKPOINT = "side_after_draw"
REDRAW_MARKER = "side_redraw"
REDRAW_REQUEST = Q(handoff__details__side_redraw__isnull=False, handoff__details__side_redraw=True)
SIDES = tuple(get_args(get_args(Side)[0]))
QUESTION = (
    "This picture is one shot of a video ad for this product: {product}. Which side of the "
    "product faces the camera?\n"
    f"Answer side: exactly one of these words: {', '.join(SIDES)}. When the product is turned "
    "between two\n"
    "sides, give the side the camera sees more of. Also answer second_side: the other side when "
    "it is turned between\n"
    "two, else none."
)
REDRAW_LINE = (
    "Scene {scene}: the first drawing came out seen from the {side}, and library photo {first} "
    "shows the {label}. It was drawn again from library photo {photo}, which shows the {side}; "
    "that is now this shot's photo."
)
CUSTOMER_REDRAW_LINE = (
    "Scene {scene}: the first drawing came out seen from the {side}, and library photo {first} "
    "shows the {label}. It was drawn again from library photo {photo}, a customer's photo "
    "that shows the {side}; that is now this shot's photo."
)
GUESSED_LINE = (
    "What only library photo {first} shows is guessed in this picture, not copied. Ways on: to "
    "show it as it really is, keep library photo {first} itself as the shot; or keep this picture "
    "and do not make that part the point of the shot."
)
GUESSED_CUSTOMER_LINE = (
    "What only library photo {first}, a customer's photo, shows is guessed in this picture, "
    "not copied. To show it as it really is, use "
    "draw_product_shots with photo_this_way set to {first}. You can also keep this "
    "picture and make a different part the point of the shot."
)
NO_MATCH_LINE = (
    "Scene {scene}: this drawing came out seen from the {side}, and no shop photo shows the "
    "product's {side}, so that side is guessed, not copied. Ways on: change the action or the "
    "camera so the {label} that library photo {photo} shows faces the camera, or keep a shop "
    "photo itself as the shot."
)


class _Product(Handoff):
    product: str


class _Answer(BaseModel):
    side: Side
    second_side: Side


class Record(BaseModel):
    first_photo: int | None
    first_label: Side
    first_customer: bool = Field(default=False, exclude_if=lambda value: not value)
    side: Side | None = None
    second_side: Side | None = None
    redraw_photo: int | None = None
    redraw_customer: bool = Field(default=False, exclude_if=lambda value: not value)
    ran: bool = False
    kept: bool = False
    lookup_failed: bool = False
    reason: str = ""

    def line(self, scene: int) -> str:
        if self.kept:
            line = (CUSTOMER_REDRAW_LINE if self.redraw_customer else REDRAW_LINE).format(
                scene=scene,
                side=self.side,
                label=self.first_label,
                first=self.first_photo,
                photo=self.redraw_photo,
            )
            guess = GUESSED_CUSTOMER_LINE if self.first_customer else GUESSED_LINE
            return f"{line} {guess.format(first=self.first_photo)}"
        if self.reason == "no matching photo":
            return NO_MATCH_LINE.format(
                scene=scene, side=self.side, label=self.first_label, photo=self.first_photo
            )
        return ""


@dataclass(frozen=True)
class Result:
    file: str
    prompt: str
    photos: list[SelectedPhoto]
    record: Record


def _label(scene: Scene, source: SelectedPhoto) -> Side:
    """Read the saved label, falling back to the same file in an older shot's library."""
    if source.side in SIDES:
        return cast(Side, source.side)
    original = source.original_file or source.file
    item = next(
        (
            item
            for item in library_items.drawing_photos(scene.job)
            if item.number == source.library_number and item.file == original
        ),
        None,
    )
    return item.side if item is not None and item.side in SIDES else "none"


def _customer_source(scene: Scene, source: SelectedPhoto) -> bool:
    if source.customer_photo:
        return True
    # Older draw receipts have the original file and number but no explicit source flag.
    number = source.library_number
    return (
        number is not None
        and scene.job.product.library.filter(
            number=number,
            file=source.original_file or source.file,
            source__came_from=CUSTOMER_PHOTO_SOURCE,
        ).exists()
    )


def check(
    step: SceneStep,
    key: str,
    prompt: str,
    files: Sequence[str],
    photos: list[SelectedPhoto],
    *,
    purpose: str,
    group: str,
    drawing_source: Callable[[int], SelectedPhoto | None],
) -> Result | None:
    """Use receipts from this shot to avoid asking or drawing twice after a restart."""
    from agents.pause import StoppedByPause

    scene = step.scene
    calls = step.tool_call.model_calls
    question = calls.filter(purpose=PURPOSE)
    receipt = question.first()
    if receipt is None and not settings.SIDE_CHECK_AFTER_DRAW:
        return None
    redrawing = calls.filter(REDRAW_REQUEST, purpose=purpose)
    previous = _redrawn(redrawing)
    if receipt is not None and isinstance(saved := (receipt.output or {}).get(CHECKPOINT), dict):
        record = Record.model_validate(saved)
        return _result(key, prompt, photos, record, previous)

    source = photos[0]
    record = Record(
        first_photo=source.library_number,
        first_label="none",
        first_customer=_customer_source(scene, source),
    )
    try:
        record.first_label = _label(scene, source)
        if receipt is None:
            product = product_card.card_of(scene.job).name
            answer = call_model(
                job=scene.job,
                purpose=PURPOSE,
                instructions=QUESTION.format(product=product),
                handoff=_Product(product=product),
                output=_Answer,
                images=[Image("The drawn picture", key)],
                single_attempt=True,
                save_intent=True,
            )
            receipt = question.first()
        elif receipt.outcome == ModelCall.Outcome.SUCCEEDED:
            answer = _Answer.model_validate(receipt.output)
        else:
            answer = None
            record.reason = _why(receipt)
    except StoppedByPause:
        raise
    except Exception as error:
        logger.warning("Scene step %s: side question failed: %s", step.pk, error)
        answer = None
        record.reason = type(error).__name__
        receipt = question.first()
    if answer is not None:
        record.side, record.second_side = answer.side, answer.second_side
        if answer.side not in ("none", record.first_label) and record.first_label != "none":
            if previous is None and settings.SIDE_CHECK_AFTER_DRAW:
                _redraw(
                    step, prompt, files, photos, purpose, group, answer.side, drawing_source, record
                )
                previous = _redrawn(redrawing)
            elif previous is None:
                record.reason = "disabled before redraw"
            if previous is not None:
                record.ran = True
                details = previous.handoff["details"]
                record.redraw_photo = details["start_from"]
                record.redraw_customer = _customer_source(
                    scene, SelectedPhoto.model_validate(details["selected_photos"][0])
                )
                record.kept = previous.outcome == ModelCall.Outcome.SUCCEEDED
                record.reason = "" if record.kept else _why(previous)
    _finish(step, receipt, record)
    return _result(key, prompt, photos, record, previous)


def _redraw(
    step: SceneStep,
    prompt: str,
    files: Sequence[str],
    photos: list[SelectedPhoto],
    purpose: str,
    group: str,
    side: Side,
    drawing_source: Callable[[int], SelectedPhoto | None],
    record: Record,
) -> None:
    from agents.pause import StoppedByPause

    scene = step.scene
    try:
        replacement = _best_photo(scene, side, photos[0].library_number, drawing_source)
    except StoppedByPause:
        raise
    except Exception as error:
        logger.warning("Scene step %s: matching side photo lookup failed: %s", step.pk, error)
        record.lookup_failed = True
        record.reason = type(error).__name__
        return
    if replacement is None:
        record.reason = "no matching photo"
        return

    record.ran = True
    record.redraw_photo = replacement.library_number
    record.redraw_customer = _customer_source(scene, replacement)
    sent_prompt, sent_files, sent_photos = _replace(prompt, files, photos, replacement)
    try:
        record_customer_source(scene, replacement)
        edit_picture(
            job=scene.job,
            purpose=purpose,
            prompt=sent_prompt,
            pictures=sent_files,
            details={
                "group": group,
                "scene": scene.number,
                "start_from": replacement.library_number,
                "selected_photos": [photo.model_dump(exclude_none=True) for photo in sent_photos],
                REDRAW_MARKER: True,
            },
            single_attempt=True,
        )
    except StoppedByPause:
        raise
    except Exception as error:
        logger.warning("Scene step %s: side redraw failed: %s", step.pk, error)
        record.reason = type(error).__name__


def _redrawn(calls: QuerySet[ModelCall]) -> ModelCall | None:
    """The redraw's call that made it, or else its last: a picture model that failed passes the
    picture to the next, so one redraw can have several calls."""
    return calls.filter(outcome=ModelCall.Outcome.SUCCEEDED).last() or calls.last()


def _why(receipt: ModelCall) -> str:
    if receipt.outcome == ModelCall.Outcome.STARTED:
        return "request interrupted"
    return receipt.error.partition(":")[0] or "unanswered"


def _best_photo(
    scene: Scene,
    side: Side,
    first: int | None,
    drawing_source: Callable[[int], SelectedPhoto | None],
) -> SelectedPhoto | None:
    job = scene.job
    for group in (real_pictures.real_pictures, real_pictures.customer_photos):
        candidates = sorted(
            (
                photo
                for photo in group(job)
                if photo.side == side
                and joined_pages.same_piece(job.product, photo.number, first)
                and (mark := product_edges.saved_mark(job, photo)) is not None
                and mark.whole
            ),
            key=lambda photo: (-(real_pictures.real_width(job, photo) or 0), photo.number),
        )
        for photo in candidates:
            if source := drawing_source(photo.number):
                return source.model_copy(update={"side": side})
    return None


def _replace(
    prompt: str, files: Sequence[str], photos: list[SelectedPhoto], source: SelectedPhoto
) -> tuple[str, list[str], list[SelectedPhoto]]:
    """Replace the first reference and leave the people, place and shot words in place."""
    old_line = photos[0].line
    if len(photos) < 2 or not photos[1].line.startswith(
        f"Image 2: {COLOUR_PHOTO_LINE.split('{colour}', 1)[0]}"
    ):
        return (
            prompt.replace(old_line, source.line, 1),
            [source.file, *files[1:]],
            [source, *photos[1:]],
        )
    # The redraw has just one product photo. Keep the colour words in the request, with no
    # second product reference, and fix the numbers of the other input pictures.
    head, divider, shot = prompt.partition("\nDraw one new photo:")
    head = head.replace(f"\n{photos[1].line}", "", 1)

    def renumber(line: str) -> str:
        return re.sub(r"(?m)^Image (\d+):", lambda found: f"Image {int(found[1]) - 1}:", line)

    head, first, later = head.partition(old_line)
    return (
        f"{head}{source.line if first else ''}{renumber(later)}{divider}{shot}",
        [source.file, *files[2:]],
        [
            source,
            *(photo.model_copy(update={"line": renumber(photo.line)}) for photo in photos[2:]),
        ],
    )


def _result(
    key: str, prompt: str, photos: list[SelectedPhoto], record: Record, redraw: ModelCall | None
) -> Result:
    if record.kept and redraw is not None and isinstance(redraw.output, dict):
        handoff = redraw.handoff
        return Result(
            str(redraw.output["file"]),
            str(handoff["prompt"]),
            [SelectedPhoto.model_validate(row) for row in handoff["details"]["selected_photos"]],
            record,
        )
    return Result(key, prompt, photos, record)


def _finish(step: SceneStep, receipt: ModelCall | None, record: Record) -> None:
    scene = step.scene
    kind = None
    line = record.line(scene.number)
    if record.side is None:
        kind = notices.SHOT_SIDE_AFTER_DRAW_UNANSWERED
        line = f"Scene {scene.number}: the drawn picture's side was unanswered ({record.reason})."
    elif record.lookup_failed:
        kind = notices.SHOT_SIDE_LOOKUP_FAILED
        line = (
            f"Scene {scene.number}: the matching side photo could not be looked up "
            f"({record.reason}). The first drawing was kept."
        )
    elif record.ran:
        kind = notices.SHOT_SIDE_REDRAWN
        if not record.kept:
            line = (
                f"Scene {scene.number}: the redraw from library photo {record.redraw_photo} "
                f"did not finish ({record.reason}). The first drawing was kept."
            )
    elif line:
        kind = notices.SHOT_SIDE_NO_MATCH
    with transaction.atomic():
        if record.ran and record.redraw_customer:
            notices.post_notice(
                scene.job,
                notices.CUSTOMER_PHOTO_SIDE_SOURCE,
                f"Scene {scene.number}: library photo {record.redraw_photo}, a customer's photo, "
                "was used for the matching-side redraw.",
                Message.Level.INFO,
                scene=scene.number,
            )
        if kind is not None:
            notices.post_notice(
                scene.job,
                kind,
                line,
                Message.Level.PROBLEM if kind.failure else Message.Level.INFO,
                scene=scene.number,
            )
        if receipt is not None:
            output: dict[str, Any] = receipt.output or {}
            receipt.output = {**output, CHECKPOINT: record.model_dump(mode="json")}
            receipt.save(update_fields=["output"])
