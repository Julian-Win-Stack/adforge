"""Real photos cut out of the page's graphics (spec #1806 Piece 5, prototype).

A page photo whose label says it has printed words (`printed_text` not "none") is often a
graphic: one or more real photos laid out with words, badges or other photos. One vision
call per such picture (`cut_graphic`) gives a box for every real photo in it; code crops
each box from the picture's own pixels, never drawn.

Julian, Dec 17 2026: only when needed. A cut is dropped when it is under MIN_WIDTH px wide,
or when the library already has the same photo at the same size or larger
(`photos.same_photo`); of several cuts of one photo the largest stays. At most MOST_CUTS a
page. A kept cut enters the library as GraphicCut(of=<the graphic's number>), labelled by the
labelling call, checked like any library picture, and is a real picture
(library_items.is_original_shop_photo).

Safe to run again: a graphic with a cut in the library is not cut again, and the call is
paid once per picture (pay_once)."""

import io
import logging
from dataclasses import dataclass

import PIL.Image
import PIL.ImageOps
from django.conf import settings
from pydantic import BaseModel, Field

from adforge import file_store
from chat.models import Message
from gateway.gateway import call_model
from gateway.types import Handoff, Image

from . import notices, photo_quality, photos
from .job_locks import LIBRARY_LOCK, one_at_a_time
from .library import GraphicCut, LibraryEntry, PagePhoto, add_to_library, library_of
from .library_items import THE_PRODUCT, WHY_IT_FAILED, label_photo
from .models import Job

logger = logging.getLogger(__name__)

# The by-hand prompt (Dec 17 2026: 26 cuts from 12 graphics, 24 clean), with its answer's
# shape given by the output schema.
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

# A cut narrower than this is dropped: the detail line (agents.shop_photo_detail).
MIN_WIDTH = 400
# At most this many cuts are kept a page (Claude's number, spec #1806).
MOST_CUTS = 12
# Two boxes of one graphic sharing this share of the smaller one's area are one photo.
MOSTLY = 0.6


class GraphicHandoff(Handoff):
    """The picture, named by where it came from, so a page read again pays nothing twice."""

    picture: str


class Found(BaseModel):
    x0: float = Field(description="Left edge, percent of the picture's width.")
    y0: float = Field(description="Top edge, percent of the picture's height.")
    x1: float = Field(description="Right edge, percent of the picture's width.")
    y1: float = Field(description="Bottom edge, percent of the picture's height.")
    shows: str = Field(description="A few words on what the photograph shows.")
    person: bool = Field(description="Whether a person is in the photograph.")


class Answer(BaseModel):
    photos: list[Found]


@dataclass
class _Cut:
    of: int
    where: str
    box: tuple[int, int, int, int]
    image: PIL.Image.Image
    look: photos.PhotoLook

    @property
    def named(self) -> str:
        return f"cut {self.box} of page picture {self.of}"


def is_graphic(item: LibraryEntry) -> bool:
    """A page photo labelled as having printed words on it."""
    return isinstance(item.source, PagePhoto) and item.printed_text not in ("", "none")


def pixels_of(found: Found, width: int, height: int) -> tuple[int, int, int, int] | None:
    """`found`'s box in px of a picture `width` by `height`, kept inside it; None when empty."""
    left, right = sorted(min(max(edge, 0.0), 100.0) for edge in (found.x0, found.x1))
    top, bottom = sorted(min(max(edge, 0.0), 100.0) for edge in (found.y0, found.y1))
    box = (
        round(left * width / 100),
        round(top * height / 100),
        round(right * width / 100),
        round(bottom * height / 100),
    )
    return box if box[2] > box[0] and box[3] > box[1] else None


def cut_graphics(job: Job, *, product_text: str | None = None) -> list[LibraryEntry]:
    """Cut the real photos out of every graphic in `job`'s library and add the kept ones;
    give back the items added. Said for the developer: what was kept and dropped, and why."""
    if not settings.GRAPHIC_CUTS:
        return []
    with one_at_a_time(LIBRARY_LOCK, str(job.product_id)):
        library = library_of(job)
        # A graphic that gave cuts once is done: its cuts are in the library.
        cut_before = {item.source.of for item in library if isinstance(item.source, GraphicCut)}
        graphics = [item for item in library if is_graphic(item) and item.number not in cut_before]
        if not graphics:
            return []
        dropped: list[str] = []
        cuts: list[_Cut] = []
        for graphic in graphics:
            cuts.extend(_cuts_of(job, graphic, dropped))
        kept = _keep(job, library, cuts, dropped)
        added: list[LibraryEntry] = []
        for cut in kept:
            item = _add(job, cut, product_text)
            if item is not None:
                added.append(item)
    if added or dropped:
        made = ", ".join(str(item.number) for item in added)
        notices.post_notice(
            job,
            notices.GRAPHIC_CUTS_MADE,
            f"Graphic cuts from page pictures {', '.join(str(g.number) for g in graphics)}: "
            f"{len(added)} kept{f' as library items {made}' if made else ''}; "
            f"{len(dropped)} dropped{': ' + '; '.join(dropped) if dropped else ''}.",
            Message.Level.INFO,
        )
    return added


def _cuts_of(job: Job, graphic: LibraryEntry, dropped: list[str]) -> list[_Cut]:
    """Every box the call gives for `graphic`, cropped; a cut under MIN_WIDTH is dropped."""
    if not file_store.exists(graphic.file):
        return []
    try:
        answer = call_model(
            job=job,
            purpose="cut_graphic",
            instructions=INSTRUCTIONS,
            handoff=GraphicHandoff(picture=_where(job, graphic)),
            output=Answer,
            images=[Image("Picture", graphic.file)],
            pay_once=True,
            images_may_move=True,
        )
    except tuple(WHY_IT_FAILED) as error:
        why = next(text for kind, text in WHY_IT_FAILED.items() if isinstance(error, kind))
        notices.post_notice(
            job,
            notices.GRAPHIC_CUT_FAILED,
            f"Finding the real photos in page picture {graphic.number} failed ({why}), so no "
            "photo is cut out of it this time.",
            Message.Level.PROBLEM,
        )
        return []
    with PIL.Image.open(io.BytesIO(file_store.read(graphic.file))) as opened:
        picture = PIL.ImageOps.exif_transpose(opened).convert("RGB")
    cuts = []
    for found in answer.photos:
        box = pixels_of(found, *picture.size)
        if box is None:
            dropped.append(f"an empty box in page picture {graphic.number}")
            continue
        if box[2] - box[0] < MIN_WIDTH:
            dropped.append(
                f"cut {box} of page picture {graphic.number}, {box[2] - box[0]} px wide "
                f"(under {MIN_WIDTH})"
            )
            continue
        image = picture.crop(box)
        data = io.BytesIO()
        image.save(data, "PNG")
        look = photos.photo_look(data.getvalue())
        if look is None:
            continue
        cuts.append(_Cut(graphic.number, _where(job, graphic), box, image, look))
    return cuts


def _keep(
    job: Job, library: list[LibraryEntry], cuts: list[_Cut], dropped: list[str]
) -> list[_Cut]:
    """The cuts to add, largest first: none the library already has at the same size or
    larger, one of several cuts of one photo (the largest), at most MOST_CUTS."""
    # A graphic's own words would hide the photo in it: graphics aren't compared with.
    others = [
        (item.number, look)
        for item in library
        if not is_graphic(item)
        and file_store.exists(item.file)
        and (look := photos.photo_look(file_store.read(item.file))) is not None
    ]
    kept: list[_Cut] = []
    for cut in sorted(cuts, key=lambda cut: cut.look.pixels, reverse=True):
        copy_of = next(
            (
                f"library item {number}"
                for number, look in others
                if look.pixels >= cut.look.pixels and photos.same_photo(cut.look, look)
            ),
            None,
        ) or next(
            (
                f"a larger {other.named}"
                for other in kept
                if _one_photo(cut, other) or photos.same_photo(cut.look, other.look)
            ),
            None,
        )
        if copy_of is not None:
            dropped.append(f"{cut.named}, a copy of {copy_of}")
        elif len(kept) >= MOST_CUTS:
            dropped.append(f"{cut.named}, over {MOST_CUTS} cuts a page")
        else:
            kept.append(cut)
    return kept


def _one_photo(cut: _Cut, larger: _Cut) -> bool:
    """Two boxes of one graphic that mostly cover each other: the same photo boxed twice."""
    if cut.of != larger.of:
        return False
    left, top = max(cut.box[0], larger.box[0]), max(cut.box[1], larger.box[1])
    right, bottom = min(cut.box[2], larger.box[2]), min(cut.box[3], larger.box[3])
    shared = max(0, right - left) * max(0, bottom - top)
    own = (cut.box[2] - cut.box[0]) * (cut.box[3] - cut.box[1])
    return shared >= MOSTLY * own


def _add(job: Job, cut: _Cut, product_text: str | None) -> LibraryEntry | None:
    """`cut` stored, labelled and added to the library; None when it can't be labelled."""
    data = io.BytesIO()
    cut.image.save(data, "PNG")
    content = data.getvalue()
    file = file_store.save(f"jobs/{job.pk}/graphic-cuts/{cut.of}.png", content)
    label = label_photo(
        job,
        file,
        f"{cut.where} cut at {cut.box}",
        THE_PRODUCT,
        named=f"a photo cut out of page picture {cut.of}",
        product_text=product_text,
    )
    if label is None:
        return None
    return add_to_library(
        job,
        file,
        label,
        GraphicCut(of=cut.of),
        pixel_note=photo_quality.pixel_note(job, file, content),
    )


def _where(job: Job, graphic: LibraryEntry) -> str:
    """The graphic named by where it came from: its page link when it has one."""
    assert isinstance(graphic.source, PagePhoto)
    photo = job.product.photos.filter(position=graphic.source.photo).first()
    return (photo.source_url if photo is not None and photo.source_url else "") or graphic.file
