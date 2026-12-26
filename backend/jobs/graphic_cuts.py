"""Bring the real photos inside page graphics into the product's picture library."""

import io
from collections import Counter
from dataclasses import dataclass, field
from functools import partial

from django.conf import settings
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, FiniteFloat

from adforge import file_store
from chat.models import Message
from gateway.gateway import call_model
from gateway.models import ModelCall
from gateway.types import Handoff
from gateway.types import Image as ModelImage

from . import notices, photo_quality, photos
from .job_locks import GRAPHIC_CUTS_LOCK, one_at_a_time
from .library import (
    GraphicCut,
    LibraryEntry,
    PagePhoto,
    PictureLabel,
    add_to_library,
    library_of,
)
from .library_items import THE_PRODUCT, WHY_IT_FAILED, _labelling_call, label_photo
from .models import Job
from .threads import PICTURE_WORK_CONCURRENCY, page_photo_answers

INSTRUCTIONS = """\
This is one picture from a shop's product page. Such pictures are often graphics: one or more \
real photographs laid out with words, logos, badges, drawn icons or plain colour panels, or \
several photographs joined in a grid. Find every real photograph in it that shows the product \
worn, held or used by a person, or the product in a real place. For each one give the largest \
rectangle that holds only that photograph: no words, no logos, no badges, no icons, no border \
and no part of another photograph. If words or a badge lie on top of a photograph, give the \
largest rectangle of it that is free of them and still shows the product. A drawing of the \
product or the product cut out on a plain panel is not a photograph to list. Give each \
rectangle as x0, y0, x1, y1 in percent of the picture's width and height, measured from the \
top left corner. If there is no such photograph, give an empty list."""

PURPOSE = "cut_graphic"
MIN_WIDTH = 400
MOST_CUTS = 12
OVERLAP = 0.6


class GraphicHandoff(Handoff):
    picture: str


class Found(BaseModel):
    x0: FiniteFloat = Field(description="Left edge, percent of the picture's width.")
    y0: FiniteFloat = Field(description="Top edge, percent of the picture's height.")
    x1: FiniteFloat = Field(description="Right edge, percent of the picture's width.")
    y1: FiniteFloat = Field(description="Bottom edge, percent of the picture's height.")
    has_face: bool = Field(description="Whether a person's face is visible inside this rectangle.")


class Answer(BaseModel):
    photos: list[Found]


@dataclass(frozen=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def area(self) -> int:
        return self.width * (self.bottom - self.top)

    @property
    def edges(self) -> tuple[int, int, int, int]:
        return self.left, self.top, self.right, self.bottom

    def overlaps(self, other: Box) -> bool:
        width = min(self.right, other.right) - max(self.left, other.left)
        height = min(self.bottom, other.bottom) - max(self.top, other.top)
        shared = max(0, width) * max(0, height)
        return shared >= OVERLAP * min(self.area, other.area)


@dataclass(frozen=True)
class Cut:
    parent: int
    box: Box
    content: bytes
    look: photos.PhotoLook
    has_face: bool


@dataclass
class GraphicResult:
    cuts: list[Cut] = field(default_factory=list)
    kept: list[int] = field(default_factory=list)
    dropped: Counter[str] = field(default_factory=Counter)
    note: str = ""
    retry: bool = False
    failures: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Ready:
    """A cut's label and pixel note, asked ahead of the deciding loop: None for one that
    failed there, which the loop then asks for again as it always did."""

    label: PictureLabel | None
    pixel_note: str | None


def _is_graphic(item: LibraryEntry) -> bool:
    return isinstance(item.source, PagePhoto) and item.printed_text not in ("", "none")


def cut_graphics(
    job: Job, *, product_text: str | None, check_on_screen: bool = True
) -> list[LibraryEntry]:
    """Add the largest distinct photographs from the page graphics, up to the page cap."""
    if not settings.GRAPHIC_CUTS:
        return []

    with one_at_a_time(GRAPHIC_CUTS_LOCK, str(job.product_id)):
        library = library_of(job)
        room = MOST_CUTS - sum(isinstance(item.source, GraphicCut) for item in library)
        # The per-graphic summary also records completed work, including empty answers.
        # A worker that stops before the summary can reuse its recorded vision answer.
        job.product.refresh_from_db(fields=["warnings"])
        done = {
            warning.get("photo_source")
            for warning in job.product.warnings
            if warning.get("kind") == notices.GRAPHIC_CUTS_MADE.name
        }
        graphics = [item for item in library if _is_graphic(item) and item.file not in done]
        if not graphics or room <= 0:
            return []

        # Every graphic is asked about at once, then cut a few at a time, as decoding a large
        # picture holds it whole in memory; its failures are told after, in graphic order.
        with page_photo_answers(partial(_asked, job), graphics) as answers:
            asked = list(answers)
        with page_photo_answers(
            lambda each: _cuts_of(*each),
            list(zip(graphics, asked, strict=True)),
            at_once=PICTURE_WORK_CONCURRENCY,
        ) as cut_up:
            results = {
                graphic.number: result for graphic, result in zip(graphics, cut_up, strict=True)
            }
        for graphic in graphics:
            for why in results[graphic.number].failures:
                _failed(job, graphic, why)
        cuts = sorted(
            (cut for result in results.values() for cut in result.cuts),
            key=lambda candidate: candidate.box.area,
            reverse=True,
        )
        others = [item for item in library if cuts and not _is_graphic(item)]
        with page_photo_answers(_look_of, others, at_once=PICTURE_WORK_CONCURRENCY) as measured:
            looks = [look for look in measured if look is not None]
        ready = _ready(job, _kept_if_all_labelled(cuts, looks, room), product_text)

        added: list[LibraryEntry] = []
        for cut in cuts:
            result = results[cut.parent]
            if len(added) == room:
                result.dropped["over the page limit"] += 1
            elif _a_copy(cut, looks):
                result.dropped["a copy already in the library at least as large"] += 1
            elif (
                item := _add(
                    job,
                    cut,
                    product_text,
                    ready.get(_name(job, cut)),
                    check_on_screen=check_on_screen,
                )
            ) is None:
                result.dropped["labelling failed"] += 1
                result.retry = True
            else:
                added.append(item)
                looks.append(cut.look)
                result.kept.append(item.number)

        for graphic in graphics:
            result = results[graphic.number]
            kept = ", ".join(map(str, result.kept))
            dropped = ", ".join(f"{count} {reason}" for reason, count in result.dropped.items())
            details = f" ({dropped})" if dropped else ""
            if result.note:
                details += f". {result.note}"
            notices.post_notice(
                job,
                notices.GRAPHIC_CUTS_MADE,
                f"Page picture {graphic.number} gave {len(result.kept)} kept"
                + (f" as library pictures {kept}" if kept else "")
                + f" and {sum(result.dropped.values())} dropped{details}.",
                Message.Level.INFO,
                photo_source=None if result.retry else graphic.file,
            )
        return added


def _look_of(item: LibraryEntry) -> photos.PhotoLook | None:
    content = file_store.read_if_kept(item.file)
    return None if content is None else photos.photo_look(content)


def _a_copy(cut: Cut, looks: list[photos.PhotoLook]) -> bool:
    """Whether `looks` holds the cut's photo at least as large."""
    return any(
        look.pixels >= cut.look.pixels and photos.same_photo(cut.look, look) for look in looks
    )


def _kept_if_all_labelled(cuts: list[Cut], looks: list[photos.PhotoLook], room: int) -> list[Cut]:
    """The cuts the deciding loop in cut_graphics should keep when every label succeeds, by
    the loop's own rules. A label that fails there frees room and drops no copy, so a cut
    kept here and labelled is nearly always kept there; at worst one label asked ahead goes
    unused."""
    seen = list(looks)
    kept: list[Cut] = []
    for cut in cuts:
        if len(kept) == room:
            break
        if not _a_copy(cut, seen):
            kept.append(cut)
            seen.append(cut.look)
    return kept


def _ready(job: Job, cuts: list[Cut], product_text: str | None) -> dict[str, _Ready]:
    """Save, label and measure `cuts` at once, ahead of the deciding loop, by their files'
    names. Nothing is told here: a failure is asked again, and told, by the loop."""

    def labelled(cut: Cut) -> PictureLabel | None:
        file = _saved(job, cut)
        try:
            return _labelling_call(job, file, _name(job, cut), THE_PRODUCT, product_text)
        except tuple(WHY_IT_FAILED):
            return None

    with page_photo_answers(labelled, cuts) as answers:
        labels = list(answers)
    # Measured a few at a time, as each holds its picture whole in memory.
    with page_photo_answers(
        photo_quality.quiet_pixel_note,
        [cut.content for cut in cuts],
        at_once=PICTURE_WORK_CONCURRENCY,
    ) as measured:
        notes = list(measured)
    return {
        _name(job, cut): _Ready(label, None if label is None else note)
        for cut, label, note in zip(cuts, labels, notes, strict=True)
    }


_FAILURES = tuple(WHY_IT_FAILED) + (OSError, Image.DecompressionBombError)


def _asked(job: Job, graphic: LibraryEntry) -> Answer | None | Exception:
    """The graphic's vision answer, or the error that stopped it, for _cuts_of to tell."""
    try:
        return _answer(job, graphic)
    except _FAILURES as error:
        return error


def _cuts_of(graphic: LibraryEntry, asked: Answer | None | Exception) -> GraphicResult:
    result = GraphicResult()
    try:
        if isinstance(asked, Exception):
            raise asked
        answer = asked
        if answer is None:
            result.note = "The vision call failed"
            return result
        if not answer.photos:
            result.note = "No photographs were found"
            return result
        with Image.open(io.BytesIO(file_store.read(graphic.file))) as opened:
            picture = ImageOps.exif_transpose(opened)
    except _FAILURES as error:
        why = next(
            (text for kind, text in WHY_IT_FAILED.items() if isinstance(error, kind)),
            "the photo couldn't be read",
        )
        result.failures.append(why)
        result.note = why
        return result

    boxes = sorted(
        [(_pixels_of(found, *picture.size), found.has_face) for found in answer.photos],
        key=lambda candidate: candidate[0].area,
        reverse=True,
    )
    accepted: list[Box] = []
    for box, has_face in boxes:
        if box.area == 0:
            result.dropped["empty box"] += 1
        elif box.width < MIN_WIDTH:
            result.dropped[f"under {MIN_WIDTH} pixels wide"] += 1
        elif any(box.overlaps(other) for other in accepted):
            result.dropped["overlapping a larger cut"] += 1
        else:
            try:
                content = _crop(picture, box)
                look = photos.photo_look(content)
            except OSError, ValueError, Image.DecompressionBombError:
                look = None
            if look is None:
                result.dropped["crop could not be read"] += 1
                result.failures.append(f"crop {box.edges} could not be read")
                continue
            accepted.append(box)
            result.cuts.append(Cut(graphic.number, box, content, look, has_face))
    return result


def _failed(job: Job, graphic: LibraryEntry, reason: str) -> None:
    notices.post_notice(
        job,
        notices.GRAPHIC_CUT_FAILED,
        f"Finding the real photos in page picture {graphic.number} failed ({reason}).",
        Message.Level.PROBLEM,
    )


def _crop(picture: Image.Image, box: Box) -> bytes:
    crop = picture.crop(box.edges)
    if crop.mode == "CMYK":
        crop = crop.convert("RGB")
    encoded = io.BytesIO()
    crop.save(encoded, format="PNG")
    return encoded.getvalue()


def _answer(job: Job, graphic: LibraryEntry) -> Answer | None:
    handoff = GraphicHandoff(picture=graphic.file)
    # Product photos and the library are shared by ads, so the same stored picture is
    # answered once even when a different ad reads the page again.
    recorded = (
        ModelCall.objects.filter(job__product_id=job.product_id, purpose=PURPOSE)
        .filter(
            handoff=handoff.model_dump(),
            outcome__in=(ModelCall.Outcome.SUCCEEDED, ModelCall.Outcome.FAILED),
        )
        .last()
    )
    if recorded is not None:
        return (
            Answer.model_validate(recorded.output)
            if recorded.outcome == ModelCall.Outcome.SUCCEEDED
            else None
        )
    return call_model(
        job=job,
        purpose=PURPOSE,
        instructions=INSTRUCTIONS,
        handoff=handoff,
        output=Answer,
        images=[ModelImage("Picture", graphic.file)],
        single_attempt=True,
    )


def _pixels_of(found: Found, width: int, height: int) -> Box:
    left, right = sorted(
        round(min(max(edge, 0), 100) * width / 100) for edge in (found.x0, found.x1)
    )
    top, bottom = sorted(
        round(min(max(edge, 0), 100) * height / 100) for edge in (found.y0, found.y1)
    )
    return Box(left, top, right, bottom)


def _name(job: Job, cut: Cut) -> str:
    position = "-".join(map(str, cut.box.edges))
    return f"jobs/{job.pk}/graphic-cuts/{cut.parent}-{position}.png"


def _saved(job: Job, cut: Cut) -> str:
    return file_store.save_once(
        _name(job, cut), lambda: cut.content, whole=lambda kept: kept == cut.content
    )


def _add(
    job: Job,
    cut: Cut,
    product_text: str | None,
    ready: _Ready | None,
    *,
    check_on_screen: bool,
) -> LibraryEntry | None:
    file = _saved(job, cut)
    label = ready.label if ready is not None else None
    if label is None:
        label = label_photo(
            job,
            file,
            _name(job, cut),
            THE_PRODUCT,
            named=f"a photo cut out of page picture {cut.parent}",
            product_text=product_text,
        )
    if label is None:
        return None
    pixel_note = ready.pixel_note if ready is not None else None
    return add_to_library(
        job,
        file,
        label,
        GraphicCut(of=cut.parent, has_face=cut.has_face),
        pixel_note=(
            photo_quality.pixel_note(job, file, cut.content) if pixel_note is None else pixel_note
        ),
        check_on_screen=check_on_screen,
    )
