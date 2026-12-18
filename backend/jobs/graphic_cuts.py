"""Bring the real photos inside page graphics into the product's picture library."""

import io
from dataclasses import dataclass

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
from .library import GraphicCut, LibraryEntry, PagePhoto, add_to_library, library_of
from .library_items import THE_PRODUCT, WHY_IT_FAILED, label_photo
from .models import Job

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


def _is_graphic(item: LibraryEntry) -> bool:
    return isinstance(item.source, PagePhoto) and item.printed_text not in ("", "none")


def cut_graphics(job: Job, *, product_text: str | None) -> list[LibraryEntry]:
    """Add the largest distinct photographs from the page graphics, up to the page cap."""
    if not settings.GRAPHIC_CUTS:
        return []

    with one_at_a_time(GRAPHIC_CUTS_LOCK, str(job.product_id)):
        library = library_of(job)
        room = MOST_CUTS - sum(isinstance(item.source, GraphicCut) for item in library)
        graphics = [item for item in library if _is_graphic(item)]
        if not graphics or room <= 0:
            return []

        cuts = [cut for graphic in graphics for cut in _cuts_of(job, graphic)]
        if not cuts:
            return []
        looks = [
            look
            for item in library
            if not _is_graphic(item)
            and (content := file_store.read_if_kept(item.file)) is not None
            and (look := photos.photo_look(content)) is not None
        ]

        added = []
        for cut in sorted(cuts, key=lambda candidate: candidate.box.area, reverse=True):
            if any(
                look.pixels >= cut.look.pixels and photos.same_photo(cut.look, look)
                for look in looks
            ):
                continue
            if (item := _add(job, cut, product_text)) is not None:
                added.append(item)
                looks.append(cut.look)
                if len(added) == room:
                    break

        if added:
            made = ", ".join(str(item.number) for item in added)
            noun = "cut" if len(added) == 1 else "cuts"
            notices.post_notice(
                job,
                notices.GRAPHIC_CUTS_MADE,
                f"Added {len(added)} graphic {noun} to the library ({made}).",
                Message.Level.INFO,
            )
        return added


def _cuts_of(job: Job, graphic: LibraryEntry) -> list[Cut]:
    try:
        answer = _answer(job, graphic)
        if answer is None or not answer.photos:
            return []
        with Image.open(io.BytesIO(file_store.read(graphic.file))) as opened:
            picture = ImageOps.exif_transpose(opened)
    except tuple(WHY_IT_FAILED) + (OSError, Image.DecompressionBombError) as error:
        why = next(
            (text for kind, text in WHY_IT_FAILED.items() if isinstance(error, kind)),
            "the photo couldn't be read",
        )
        notices.post_notice(
            job,
            notices.GRAPHIC_CUT_FAILED,
            f"Finding the real photos in page picture {graphic.number} failed ({why}), so no "
            "photo is cut out of it this time.",
            Message.Level.PROBLEM,
        )
        return []

    boxes = sorted(
        (_pixels_of(found, *picture.size) for found in answer.photos),
        key=lambda box: box.area,
        reverse=True,
    )
    accepted: list[Box] = []
    cuts = []
    for box in boxes:
        if box.width < MIN_WIDTH or box.area == 0 or any(box.overlaps(other) for other in accepted):
            continue
        crop = picture.crop(box.edges)
        if crop.mode == "CMYK":
            crop = crop.convert("RGB")
        encoded = io.BytesIO()
        crop.save(encoded, format="PNG")
        content = encoded.getvalue()
        if (look := photos.photo_look(content)) is not None:
            accepted.append(box)
            cuts.append(Cut(graphic.number, box, content, look))
    return cuts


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


def _add(job: Job, cut: Cut, product_text: str | None) -> LibraryEntry | None:
    position = "-".join(map(str, cut.box.edges))
    name = f"jobs/{job.pk}/graphic-cuts/{cut.parent}-{position}.png"
    file = file_store.save_once(name, lambda: cut.content, whole=lambda kept: kept == cut.content)
    label = label_photo(
        job,
        file,
        name,
        THE_PRODUCT,
        named=f"a photo cut out of page picture {cut.parent}",
        product_text=product_text,
    )
    if label is None:
        return None
    return add_to_library(
        job,
        file,
        label,
        GraphicCut(of=cut.parent),
        pixel_note=photo_quality.pixel_note(job, file, cut.content),
    )
