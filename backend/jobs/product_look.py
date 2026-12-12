"""The look line: what the product really looks like, written once per product from the
shop's real photos and proportions measured on one enlarged cut of the product, and added by
code to every drawing of the product (ADR 0030)."""

import io
import json
import logging
import re
import threading
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any

import PIL.Image
import PIL.ImageOps
from django.db import connection, transaction
from django.utils import timezone
from pydantic import BaseModel, Field

from adforge import file_store
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from chat.models import Message, Session
from gateway.gateway import call_model, charged_to, edit_picture, text_step
from gateway.types import Handoff, Image

from . import job_locks, library_items, notices, page, product_card, product_options
from .library import LibraryEntry, library_of
from .models import Job, PlanCard, ProducedItem, Product, SceneStep
from .threads import closing_its_connection

logger = logging.getLogger(__name__)

PURPOSE = "write_product_look"
MEASURE_PURPOSE = "pick_measuring_photo"
# The look test (#1557): two test pictures drawn from the look line, the drawn product found
# in each, and the drawn product compared with the real one.
TEST_PURPOSE = "draw_look_test"
BOX_PURPOSE = "find_drawn_product"
COMPARE_PURPOSE = "compare_product_look"
PENDING = "pending"
READY = "ready"
FAILED = "failed"
# The writer sees at most this many real photos, close-ups first.
MOST_PHOTOS = 8
# The writer waits this long at most for the Product card's real size, written beside it.
CARD_WAIT_SECONDS = 60
# The measuring cut is enlarged so its longest side is this long.
MEASURING_SIDE = 1536
# The cut keeps this share of the product's box around it on each side.
CUT_MARGIN = 0.06
DRAWING_LINE = "What the product looks like in the shop's real photos: {look}"
# What the shop owner is shown with the first plan card, once per chat.
OWNER_LINE = (
    "How I read your product from its photos (I add this to every picture I draw of it; tell "
    "me if anything is wrong and I'll fix it):\n{look}"
)
# A measure read on a test picture may be this far from the real one, relative (Julian, Dec 10
# 2026: a starting number).
TOLERANCE = 0.15
# After the first writing, the look line is rewritten at most this many times.
MOST_REWRITES = 2
# The whole step (writing and test) saves its best version so far and stops after this long.
TIME_LIMIT_SECONDS = 8 * 60
# The real and the drawn cut the comparer sees are scaled so the product is this tall.
CUT_HEIGHT = 768
# No cut is longer than this on a side.
LONGEST_CUT = 2 * MEASURING_SIDE
IN_HAND = "in_hand"
IN_USE = "in_use"
TEST_SHOTS = {
    IN_HAND: (
        "Draw one sharp vertical phone photo: the product held close in a person's hand or "
        "lying on an open palm, close up, filling much of the frame, plain soft background, "
        "daylight."
    ),
    IN_USE: (
        "Draw one sharp vertical phone photo, medium-close, of an adult using or wearing the "
        "product at its real size: {use}"
    ),
}
REAL_PHOTO_LINE = (
    "Image 1: The product, a real photo of it (library photo {number}). Match its design, "
    "colours and lettering exactly."
)
REAL_SIZE_LINE = "Real size of the product: {size}"

MEASURE_INSTRUCTIONS = """These are the shop's real photos of one product. Pick the measuring
photo: the one that shows the product largest and sharpest, front on, in its true colour. Give
its library number and a tight box around the whole product in it (left, top, right, bottom as
shares of the photo's width and height, 0 to 1)."""

WRITER_INSTRUCTIONS = """Write what this product really looks like, so a picture model that never
saw it draws it exactly. You see the shop's real photos and the measuring cut: the product cut
out of the measuring photo and enlarged.

Answer each part from the photos and the page:
- what_it_is: what it is, in one line.
- parts: each visible part, named.
- size: the real size of the main part, and that size compared with something every picture
  model knows that fits this product (a coin, a fingertip, a hand, where it sits on the body,
  a piece of furniture). Use a size from the page only for the part a measure shows it belongs
  to (a page size that matches a measured share of the main part belongs to that part). A page
  size that fits no measure is quoted exactly as the page wrote it, without adding "wide",
  "tall" or "thick".
- proportions: the measured proportions, each as a share in words a person would use ("each
  arm is about a quarter of the height").
- depth: a flat sheet, thin, or a solid block; how much of the side shows when it turns. A
  side face that shows in a photo taken from the front means the piece is thick: say how thick
  against its width (as a share, "about a third of the arm's width"), not flat or thin. When
  no real photo shows a side, say that no photo shows it and write only what the photos allow.
- edges_and_surface: the shape of ends and corners, finish, texture.
- joins: how the parts join, every joint said exactly.
- missing: what most products of this kind have that this one doesn't, said plainly.
- colour_and_material: the true colour and material; when one photo's light tints the
  product, which library photo shows the true colour, and the colour it is not.
- printed_words: printed words exactly as written, or that there are none; printed artwork
  is not described, it is taken from the photo.
- sides: each side the photos show, named; for a side no photo shows, say so.
- anything_else: anything else about how it looks: only what matters for drawing it and fits
  none of the parts above. Leave it empty when there is nothing.
- use_line: one line on how this product is normally used or worn by an adult (not part of
  the description).
- measures: three to six proportions that matter for this product's shape, read off the
  measuring cut, each a share of the main part's longest side or of another named part, with
  a plain name that can be measured again on another picture ("arm width / cross height"),
  and its value as a number (0.24).
- longest_side_mm: the main part's longest side in millimetres, as a number, from the page's
  size or a size the photos make plain; null when neither says.

Word rules: no soft or sales words (dainty, delicate, elegant, sleek and the like). For every
shape fact say what it is and what it is not ("short and chunky, not slim"). Only what the
photos and the page give; never a guess written as a fact. Short sentences, no headings.

When the page sells a set of different-looking pieces, describe the set once and each
different-looking piece in its own sentence naming its library photo number. When the page
sells colours or sizes of one product, describe the shape once; the colour comes from the
chosen option's photo. When the photos show several options (each photo line names its
option), colour_and_material gives the material and says that each option's colour is taken
from that option's photo; never give one option's colour as the product's colour.

When earlier parts and differences are given, test pictures drawn from the earlier parts did
not match the real product. Rewrite only the parts the differences show were off, so the next
drawing matches; keep the other parts word for word as they were."""

BOX_INSTRUCTIONS = """Find the product shown in the reference photo inside the drawn picture.
Give a tight box around the whole product in the drawn picture (left, top, right, bottom as
shares of the picture's width and height, 0 to 1). If it is not there, give a box of zero
size."""

COMPARE_INSTRUCTIONS = """Two cuts of one product at the same product height: the real product
from the shop's photo, and the product a picture model drew from the look line. Compare the
drawn product with the real one, part by part, as a careful inspector would.
For each part, say whether the drawn product is the same as the real one, and in one line what
differs. Same means: a part is there or not there in both, parts join the same way, block or
flat the same, the same colour, the same printed words. A difference you can't be sure of
because the drawn product is too small or hidden counts as the same: say same and note it in
the line.
Then measure each named measure on the drawn product, the same way it was measured on the
real one, and give the share you read."""


# The look line's parts after its first line, in order, with the label each is joined under.
PART_LABELS = {
    "parts": "Parts",
    "size": "Size",
    "proportions": "Proportions",
    "depth": "Depth",
    "edges_and_surface": "Edges and surface",
    "joins": "How the parts join",
    "missing": "What most products of this kind have that this one doesn't",
    "colour_and_material": "Colour and material",
    "printed_words": "Printed words",
    "sides": "Sides the photos show",
    "anything_else": "Anything else",
}
# Each part's name as the Producer may give it when correcting it: its field name, or its label.
PART_NAMES = {"what_it_is": "What it is", **PART_LABELS}
# The one part the owner's correction may empty.
EMPTIABLE_PART = "anything_else"

_writing = ThreadPoolExecutor(max_workers=2, thread_name_prefix="product-look")


class Box(BaseModel):
    left: float
    top: float
    right: float
    bottom: float


WHOLE = Box(left=0, top=0, right=1, bottom=1)


class Measured(BaseModel):
    photo: int
    box: Box


class Measure(BaseModel):
    name: str
    share: float


class LookParts(BaseModel):
    """The fixed parts of the look line, the same for every physical product."""

    what_it_is: str
    parts: str
    size: str
    proportions: str
    depth: str
    edges_and_surface: str
    joins: str
    missing: str
    colour_and_material: str
    printed_words: str
    sides: str
    anything_else: str = ""


NO_PARTS = LookParts.model_validate(dict.fromkeys(LookParts.model_fields, ""))


class WrittenLook(LookParts):
    """The writer's answer: the parts, and for code only, how the product is used and the
    measures read off the measuring cut."""

    use_line: str
    measures: list[Measure] = Field(default_factory=list)
    longest_side_mm: float | None = None


class _MeasureHandoff(Handoff):
    product_url: str
    photos: list[str]


class _LookHandoff(Handoff):
    product_url: str
    page_text: str
    real_size: str
    photos: list[str]
    options: list[str]
    measuring_photo: int
    measuring_cut: str
    earlier: str = ""
    differences: list[str] = Field(default_factory=list)


class _BoxHandoff(Handoff):
    round: int
    picture: str
    test_picture: str


class _CompareHandoff(Handoff):
    round: int
    picture: str
    look: str
    real_cut: str
    drawn_cut: str
    parts: list[str]
    measures: list[str]


class Found(BaseModel):
    box: Box


class PartCheck(BaseModel):
    same: bool
    what_differs: str


class Compared(BaseModel):
    """The comparer's answer: each compared part, and each named measure read on the drawn
    product."""

    parts: PartCheck
    depth: PartCheck
    edges_and_surface: PartCheck
    joins: PartCheck
    missing: PartCheck
    colour_and_material: PartCheck
    printed_words: PartCheck
    measures: list[Measure] = Field(default_factory=list)


# The parts the comparer answers for, in order.
COMPARED_PARTS = tuple(name for name in Compared.model_fields if name != "measures")


@dataclass(frozen=True)
class Written:
    """One written look: its parts, the photo and cut it was measured on, and what the
    writer gave for code (the use line and the measures)."""

    parts: WrittenLook
    measuring: LibraryEntry
    measuring_cut: str
    # The measuring photo was used whole, as its product couldn't be boxed.
    whole: bool = False

    @property
    def look(self) -> str:
        return joined(self.parts)


def joined(parts: LookParts) -> str:
    """The look line: the one-line "what it is", then each part in order under its label; an
    empty part is left out."""
    first = " ".join(parts.what_it_is.split()).rstrip(".")
    lines = [f"{first}."] if first else []
    for name, label in PART_LABELS.items():
        text = " ".join(str(getattr(parts, name)).split()).rstrip(".")
        if text:
            lines.append(f"{label}: {text}.")
    return " ".join(lines)


def real_photos(job: Job) -> list[LibraryEntry]:
    """The product's real photos of every option, as they came (page photos and owner photos,
    never a video frame, a face-swapped copy or a drawn picture), how-to photos left out: the
    product alone first, then side photos, then by library number."""
    items = [
        item
        # Every option's photos: the look line is one per product, shared by ads of any option.
        for item in library_items.originals_in(job, library_of(job), option="")
        if library_items.is_original_shop_photo(item) and item.kind != "how-to"
    ]
    return sorted(items, key=lambda item: (item.alone != "yes", item.kind != "side", item.number))


def look_of(product: Product) -> str:
    return product.product_look.strip()


def shows_product(job: Job, sent: Iterable[tuple[int | None, bool]]) -> bool:
    """Whether a drawing sent these pictures (each its library number, and whether code added
    it as a view of the product) draws the product: one is an ad's planned product photo, a
    real photo of the product or a view of it."""
    planned = set(job.product_photos)
    real = {item.number for item in real_photos(job)}
    return any(view or number in planned or number in real for number, view in sent)


def line_for_drawing(job: Job, sent: Iterable[tuple[int | None, bool]]) -> str:
    """The look line for a drawing that sent these pictures: "" unless it draws the product
    (`shows_product`); otherwise written now when it isn't yet."""
    return drawing_line(job) if shows_product(job, sent) else ""


def drawing_line(job: Job) -> str:
    """The line code adds to a drawing of the product: written now when it isn't yet. Read
    from the database again after the wait, as a Product loaded before it was saved lacks it."""
    ensure(job)
    look = look_of(Product.objects.get(pk=job.product_id))
    return DRAWING_LINE.format(look=look) if look else ""


def current_starting_picture(scene_pk: int) -> ProducedItem | None:
    """A scene's newest finished starting picture."""
    return (
        ProducedItem.objects.filter(
            scene_id=scene_pk,
            kind=ProducedItem.Kind.STARTING_PICTURE,
            step__status=SceneStep.Status.FINISHED,
        )
        .exclude(file="")
        .order_by("-created_at", "-pk")
        .first()
    )


def _carries(prompt: str, line: str) -> bool:
    """Whether a picture's saved request holds `line` whole, as the look line code added
    (followed by the next line, the next picture's job or the design line), not just the
    start of a longer, older look line."""
    return bool(
        re.search(
            re.escape(line) + r"(?=\s*$|\n| Image \d| " + re.escape(PRODUCT_DESIGN_LINE) + ")",
            prompt,
        )
    )


def drawn_with_an_older_look(session: Session, *, leave_out: int | None = None) -> list[str]:
    """The scenes, in every ad of the chat, whose current starting picture was drawn with a
    look line that is not the current one (its saved request holds a look line, and not
    the product's current one), each as "ad N scene M" or, in a one-ad chat, "scene M";
    the scene `leave_out` (a Scene pk) left out. Code never redoes them by itself."""
    jobs = list(Job.objects.filter(session=session).order_by("number"))
    start = DRAWING_LINE.split("{look}")[0]
    older = []
    for job in jobs:
        look = look_of(Product.objects.get(pk=job.product_id))
        current = DRAWING_LINE.format(look=look) if look else ""
        for scene in job.scenes.order_by("number"):
            if scene.pk == leave_out:
                continue
            picture = current_starting_picture(scene.pk)
            if picture is None or start not in picture.text:
                continue
            if current and _carries(picture.text, current):
                continue
            older.append(
                f"ad {job.number} scene {scene.number}"
                if len(jobs) > 1
                else f"scene {scene.number}"
            )
    return older


def older_look_line(older: list[str]) -> str:
    """What the Producer is told of the scenes `drawn_with_an_older_look` gives."""
    return (
        f"Starting pictures drawn with an older look line: {', '.join(older)}. Code does not "
        "redo them: offer the owner to redo them."
    )


def start(job: Job) -> None:
    """Write the look line in the background once the page's photos are in the library. A
    product read before the look line existed (blank) or left pending by a worker restart is
    started again; one already ready or failed is not."""
    product = Product.objects.get(pk=job.product_id)
    if product.product_look_status in (READY, FAILED) or not real_photos(job):
        return
    Product.objects.filter(pk=product.pk, product_look_status="").update(
        product_look_status=PENDING
    )
    try:
        _writing.submit(copy_context().run, _write_in_background, job)
    except RuntimeError:
        # A worker shutting down leaves it pending: the first drawing of the product writes it.
        logger.exception("Job %s: the look line could not be queued", job.pk)
        notices.post_notice(
            product,
            notices.PRODUCT_LOOK_FALLBACK,
            "The look line couldn't be queued after the page read; the first drawing of the "
            "product writes it.",
            Message.Level.PROBLEM,
        )


def _write_in_background(job: Job) -> None:
    try:
        closing_its_connection(ensure, job)
    except Exception:
        # This task has no waiter: a drawing that needs the look line writes it itself.
        logger.exception("Job %s: the background look line write stopped", job.pk)


def ensure(job: Job) -> str:
    """The look line, written now when it isn't yet, one writer at a time per product: written,
    then tested on two test pictures and rewritten where they differ from the real product
    (`LookTest`). The status stays pending until the test is over, so a drawing of the product
    waits for the tested version. A failure never blocks: with nothing written the status is
    failed, a developer notice says why, and drawings go without it."""
    with job_locks.one_at_a_time(job_locks.PRODUCT_LOOK_LOCK, str(job.product_id)):
        started = _now()
        product = Product.objects.get(pk=job.product_id)
        if product.product_look_status in (READY, FAILED):
            return look_of(product)
        product = _after_the_card(product)
        if product.product_card_status == product_card.PENDING:
            notices.post_notice(
                product,
                notices.PRODUCT_LOOK_WITHOUT_CARD,
                f"The Product card was still being written after {CARD_WAIT_SECONDS} s, so the "
                "look line is written without the card's real size.",
                Message.Level.INFO,
            )
        photos = real_photos(job)[:MOST_PHOTOS]
        if not photos:
            _failed(product, "no real photo of the product is in the library")
            return ""
        try:
            with charged_to(None):
                written = write(job, product, photos)
            writing_seconds = _now() - started
        except Exception as error:
            logger.exception("Job %s: the look line couldn't be written", job.pk)
            _failed(product, str(error) or type(error).__name__)
            return ""
        test = LookTest(job, product, photos, written, started, writing_seconds)
        with charged_to(None):
            parts = test.run()
        kept = _keep_unless_ready(product, parts)
        test.report(kept)
        if kept:
            _size_from_photos(job)
    # A plan card shown while it was written left the owner's message to whoever saves it.
    _shown_once_planned(job)
    return look_of(Product.objects.get(pk=job.product_id))


def _size_from_photos(job: Job) -> None:
    """Prototype (size from the shop's photos): with no size on the page, the product's
    size read from the shop's own photos of it worn or held, kept as the page's would be
    and marked as read from the photos."""
    from jobs import body_measure

    product = Product.objects.get(pk=job.product_id)
    if (product.product_look_parts or {}).get("longest_side_mm") is not None:
        return
    with charged_to(None):
        read = body_measure.size_from_photos(job)
    if read is None:
        return
    mm, record = read
    with transaction.atomic():
        kept = Product.objects.select_for_update().get(pk=product.pk)
        if (kept.product_look_parts or {}).get("longest_side_mm") is not None:
            return
        kept.product_look_parts = {
            **(kept.product_look_parts or {}),
            "longest_side_mm": mm,
            body_measure.SIZE_FROM: body_measure.FROM_PHOTOS,
            "longest_side_photos": record,
        }
        kept.save(update_fields=["product_look_parts"])


def _now() -> float:
    return time.monotonic()


def _after_the_card(product: Product) -> Product:
    """The product once its Product card is written, so the writer is given the card's real
    size; a card still pending after CARD_WAIT_SECONDS is not waited for longer."""
    deadline = time.monotonic() + CARD_WAIT_SECONDS
    while product.product_card_status == product_card.PENDING and time.monotonic() < deadline:
        time.sleep(0.5)
        product = Product.objects.get(pk=product.pk)
    return product


def write(job: Job, product: Product, photos: list[LibraryEntry]) -> Written:
    """Measure, then write the look line's parts from `photos` and the measuring cut."""
    measuring, cut, whole = _measuring_cut(job, product, photos)
    return _written(job, product, photos, measuring, cut, whole=whole)


def rewrite(
    job: Job, product: Product, photos: list[LibraryEntry], earlier: Written, differences: list[str]
) -> Written:
    """The look line written again from `earlier`'s parts and the differences its test
    pictures showed, on the same measuring cut; the measures stay the first writing's."""
    again = _written(
        job,
        product,
        photos,
        earlier.measuring,
        earlier.measuring_cut,
        whole=earlier.whole,
        earlier=earlier.parts,
        differences=differences,
    )
    parts = again.parts.model_copy(update={"measures": earlier.parts.measures})
    return Written(
        parts=parts,
        measuring=earlier.measuring,
        measuring_cut=earlier.measuring_cut,
        whole=earlier.whole,
    )


def _written(
    job: Job,
    product: Product,
    photos: list[LibraryEntry],
    measuring: LibraryEntry,
    cut: str,
    *,
    whole: bool,
    earlier: WrittenLook | None = None,
    differences: list[str] | None = None,
) -> Written:
    shown = (
        f"Measuring photo (library photo {measuring.number}, whole, enlarged: the product "
        "couldn't be boxed)"
        if whole
        else f"Measuring cut (library photo {measuring.number}, enlarged)"
    )
    handoff = _LookHandoff(
        product_url=product.product_url,
        page_text=page.for_model(product.page_text_full or product.page_text),
        real_size=product.real_size,
        photos=[library_items.library_line(item) for item in photos],
        options=product_options.shown_names(job),
        measuring_photo=measuring.number,
        measuring_cut=cut,
        earlier=(
            LookParts.model_validate(earlier.model_dump()).model_dump_json() if earlier else ""
        ),
        differences=differences or [],
    )
    parts = call_model(
        job=job,
        purpose=PURPOSE,
        instructions=WRITER_INSTRUCTIONS,
        handoff=handoff,
        output=WrittenLook,
        images=[
            *_photo_images(photos),
            Image(shown, cut),
        ],
        pay_once=True,
    )
    return Written(parts=parts, measuring=measuring, measuring_cut=cut, whole=whole)


def _measuring_cut(
    job: Job, product: Product, photos: list[LibraryEntry]
) -> tuple[LibraryEntry, str, bool]:
    """The measuring photo and the product cut out of it, enlarged, and whether the pick
    failed so the first real photo is used whole (a developer notice says why)."""
    name = f"product-looks/{product.pk}/measuring-cut.png"
    try:
        picked = call_model(
            job=job,
            purpose=MEASURE_PURPOSE,
            instructions=MEASURE_INSTRUCTIONS,
            handoff=_MeasureHandoff(
                product_url=product.product_url,
                photos=[library_items.library_line(item) for item in photos],
            ),
            output=Measured,
            images=_photo_images(photos),
            pay_once=True,
        )
        measuring = next(item for item in photos if item.number == picked.photo)
        return measuring, cut(measuring.file, picked.box, name), False
    except Exception as error:
        logger.warning("Job %s: the measuring pick failed: %s", job.pk, error)
        notices.post_notice(
            product,
            notices.PRODUCT_LOOK_FALLBACK,
            "The measuring photo couldn't be picked, so the look line is measured on library "
            f"photo {photos[0].number} whole: {error}",
            Message.Level.PROBLEM,
        )
        return photos[0], cut(photos[0].file, WHOLE, name), True


def _photo_images(photos: list[LibraryEntry]) -> list[Image]:
    return [Image(f"Library photo {item.number}", item.file) for item in photos]


def cut(key: str, box: Box, name: str, *, height: int = 0) -> str:
    """The picture at `key` cut at `box` with a small margin, scaled so its longest side is
    MEASURING_SIDE, or to `height` when given, saved as `name`."""
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        picture = PIL.ImageOps.exif_transpose(opened).convert("RGB")
    photo_width, photo_height = picture.size
    left, right = sorted(min(max(edge, 0.0), 1.0) for edge in (box.left, box.right))
    top, bottom = sorted(min(max(edge, 0.0), 1.0) for edge in (box.top, box.bottom))
    if right - left < 0.005 or bottom - top < 0.005:
        raise ValueError("the product's box is empty")
    margin_x = (right - left) * CUT_MARGIN
    margin_y = (bottom - top) * CUT_MARGIN
    piece = picture.crop(
        (
            round(max(0.0, left - margin_x) * photo_width),
            round(max(0.0, top - margin_y) * photo_height),
            round(min(1.0, right + margin_x) * photo_width),
            round(min(1.0, bottom + margin_y) * photo_height),
        )
    )
    return _scaled(piece, name, height=height)


def _scaled_copy(key: str, name: str, *, height: int) -> str:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        picture = opened.convert("RGB")
    return _scaled(picture, name, height=height)


def _scaled(picture: PIL.Image.Image, name: str, *, height: int = 0) -> str:
    """`picture` scaled to `height`, or so its longest side is MEASURING_SIDE; never longer
    than LONGEST_CUT on a side, as a thin, wide product scaled to a height would be."""
    scale = height / picture.height if height else MEASURING_SIDE / max(picture.size)
    scale = min(scale, LONGEST_CUT / max(picture.size))
    size = (max(1, round(picture.width * scale)), max(1, round(picture.height * scale)))
    data = io.BytesIO()
    picture.resize(size, PIL.Image.Resampling.LANCZOS).save(data, format="PNG")
    return file_store.save(name, data.getvalue())


class _OutOfTime(Exception):
    pass


class LookTest:
    """The look line's test (#1557): each round draws two test pictures from the look line at
    the same time, finds the drawn product in each, and has the comparer set it beside the real
    one; code decides. A round that fails has the look line rewritten where it differed, at
    most MOST_REWRITES times. Nothing here raises: an error ends the test and keeps a version.
    Every round is kept in a record saved as JSON for Julian."""

    def __init__(
        self,
        job: Job,
        product: Product,
        photos: list[LibraryEntry],
        first: Written,
        started: float,
        writing_seconds: float,
    ) -> None:
        self.job = job
        self.product = product
        self.photos = photos
        self.first = first
        self.started = started
        # A rewrite is started only with at least this long left: the first writing's time.
        self.writing_seconds = writing_seconds
        self.started_at = timezone.now()
        self.measures = [each for each in first.parts.measures if each.share > 0]
        self.rounds: list[dict[str, Any]] = []
        self.saved_round = 0
        self.passed = False
        self.stopped_on_time = False
        self.error = ""
        self.real_cut = ""

    def run(self) -> LookParts:
        """The version to save: the first that passed; else, after an error in a test, the
        newest written; else the tested one with the fewest differences (the later one on a
        tie); with none tested, the first writing."""
        written = self.first
        versions: list[Written] = []
        best = 0
        while True:
            versions.append(written)
            number = len(versions)
            done: dict[str, Any] = {
                "round": number,
                "look": written.look,
                "parts": written.parts.model_dump(),
                "pictures": {},
                "differences": [],
                "tested": False,
                "passed": False,
            }
            self.rounds.append(done)
            if self._left() <= 0:
                self.stopped_on_time = True
                break
            try:
                self._test(number, written, done["pictures"])
            except _OutOfTime:
                self.stopped_on_time = True
                break
            except Exception as error:
                logger.warning("Job %s: the look test stopped: %s", self.job.pk, error)
                self.error = f"round {number}: {error}"
                best = number
                break
            found = [line for each in done["pictures"].values() for line in each["differences"]]
            done.update(differences=found, tested=True, passed=not found)
            if not best or len(found) <= len(self.rounds[best - 1]["differences"]):
                best = number
            if not found:
                self.passed = True
                break
            if number > MOST_REWRITES:
                break
            if self._left() < self.writing_seconds:
                # A rewrite started now would run past the limit, holding drawings back.
                self.stopped_on_time = True
                break
            try:
                written = rewrite(self.job, self.product, self.photos, written, found)
            except Exception as error:
                logger.warning("Job %s: the look line rewrite failed: %s", self.job.pk, error)
                self.error = f"rewrite {number + 1}: {error}"
                break
        self.saved_round = best or 1
        return versions[self.saved_round - 1].parts

    def _left(self) -> float:
        return TIME_LIMIT_SECONDS - (_now() - self.started)

    def _test(self, number: int, written: Written, pictures: dict[str, Any]) -> None:
        """Both test pictures of a round, drawn and compared at the same time, each filling
        its entry in `pictures`. Raises on the first error, or _OutOfTime at the limit."""
        if not self.real_cut:
            self.real_cut = _scaled_copy(
                written.measuring_cut, self._name("real-cut.png"), height=CUT_HEIGHT
            )
        # Each worker fills a dict of its own; only a finished one is copied into the record,
        # so a worker still running after the time limit never changes it.
        found: dict[str, dict[str, Any]] = {name: {"differences": []} for name in TEST_SHOTS}
        if connection.in_atomic_block:
            # A caller holding an open transaction needs its own connection to see its writes.
            for name in TEST_SHOTS:
                try:
                    self._picture(number, written, name, found[name])
                finally:
                    pictures[name] = found[name]
            return
        stopped = threading.Event()
        pool = ThreadPoolExecutor(max_workers=len(TEST_SHOTS), thread_name_prefix="look-test")
        try:
            asked = {
                name: pool.submit(
                    copy_context().run,
                    closing_its_connection,
                    self._picture,
                    number,
                    written,
                    name,
                    dict(found[name]),
                    stopped,
                )
                for name in TEST_SHOTS
            }
            done, waiting = wait(asked.values(), timeout=max(self._left(), 0))
            for name, future in asked.items():
                if future not in done:
                    pictures[name] = {"differences": [], "error": "stopped at the time limit"}
                elif future.exception() is None:
                    pictures[name] = future.result()
                else:
                    pictures[name] = {"differences": [], "error": str(future.exception())}
            for future in done:
                future.result()
            if waiting:
                raise _OutOfTime
        finally:
            # A worker still drawing stops before its next paid call.
            stopped.set()
            pool.shutdown(wait=False, cancel_futures=True)

    def _picture(
        self,
        number: int,
        written: Written,
        name: str,
        found: dict[str, Any],
        stopped: threading.Event | None = None,
    ) -> dict[str, Any]:
        """One test picture drawn, its product found and compared, all kept in `found`."""
        with text_step():
            try:
                self._draw_and_compare(number, written, name, found, stopped or threading.Event())
            except Exception as error:
                found["error"] = str(error) or type(error).__name__
                raise RuntimeError(f"{name}: {found['error']}") from error
        return found

    def _draw_and_compare(
        self,
        number: int,
        written: Written,
        name: str,
        found: dict[str, Any],
        stopped: threading.Event,
    ) -> None:
        def go_on() -> None:
            if stopped.is_set():
                raise _OutOfTime("stopped at the time limit")

        size = product_card.card_of(self.product).size_words.strip()
        prompt = "\n".join(
            line
            for line in [
                REAL_PHOTO_LINE.format(number=written.measuring.number),
                TEST_SHOTS[name].format(use=written.parts.use_line.strip()),
                REAL_SIZE_LINE.format(size=size) if size else "",
                DRAWING_LINE.format(look=written.look),
                PRODUCT_DESIGN_LINE,
            ]
            if line
        )
        found["request"] = {"prompt": prompt, "pictures": [written.measuring.file]}
        go_on()
        picture = edit_picture(
            job=self.job,
            purpose=TEST_PURPOSE,
            prompt=prompt,
            pictures=[written.measuring.file],
            details={"round": number, "picture": name},
        )
        found["test_picture"] = picture
        go_on()
        box = call_model(
            job=self.job,
            purpose=BOX_PURPOSE,
            instructions=BOX_INSTRUCTIONS,
            handoff=_BoxHandoff(round=number, picture=name, test_picture=picture),
            output=Found,
            images=[
                Image("Reference photo", written.measuring_cut),
                Image("Drawn picture", picture),
            ],
        ).box
        found["box"] = box.model_dump()
        drawn = cut(picture, box, self._name(f"round-{number}-{name}.png"), height=CUT_HEIGHT)
        found["real_cut"] = self.real_cut
        found["drawn_cut"] = drawn
        go_on()
        compared = call_model(
            job=self.job,
            purpose=COMPARE_PURPOSE,
            instructions=COMPARE_INSTRUCTIONS,
            handoff=_CompareHandoff(
                round=number,
                picture=name,
                look=written.look,
                real_cut=self.real_cut,
                drawn_cut=drawn,
                parts=[f"{part}: {PART_LABELS[part]}" for part in COMPARED_PARTS],
                measures=[each.name for each in self.measures],
            ),
            output=Compared,
            images=[Image("Real product", self.real_cut), Image("Drawn product", drawn)],
        )
        found["parts"] = {part: getattr(compared, part).model_dump() for part in COMPARED_PARTS}
        found["measures"], found["differences"] = differences(name, compared, self.measures)

    def _name(self, file: str) -> str:
        return f"product-looks/{self.product.pk}/test/{file}"

    def report(self, kept: bool) -> None:
        """Save the record and post the notice: passed (not a failure), or no version passed
        or the test could not run (a failure kind)."""
        key = self._save_record(kept)
        where = f" Record: {key}." if key else ""
        meanwhile = "" if kept else " A look line saved meanwhile was kept instead."
        if self.passed:
            notices.post_notice(
                self.product,
                notices.PRODUCT_LOOK_TESTED,
                f"The look line passed its test in round {self.saved_round}.{meanwhile}{where}",
                Message.Level.INFO,
            )
            return
        saved = self.rounds[self.saved_round - 1]
        still = "; ".join(saved["differences"]) if saved["tested"] else "not tested"
        if self.error and not saved["tested"]:
            why = f"the test could not run ({self.error}), so round {self.saved_round} was saved"
        else:
            why = (
                f"no version passed in {len(self.rounds)} rounds"
                + (" (stopped at the time limit)" if self.stopped_on_time else "")
                + f"; round {self.saved_round} was saved. Still different: {still}"
                + (f". Also: {self.error}" if self.error else "")
            )
        notices.post_notice(
            self.product,
            notices.PRODUCT_LOOK_TEST_FAILED,
            f"The look line test: {why}.{meanwhile}{where}",
            Message.Level.PROBLEM,
        )

    def _save_record(self, kept: bool) -> str:
        record = {
            "started_at": self.started_at.isoformat(),
            "finished_at": timezone.now().isoformat(),
            "seconds": round(_now() - self.started, 1),
            "stopped_on_time": self.stopped_on_time,
            "measuring_photo": self.first.measuring.number,
            "measuring_cut": self.first.measuring_cut,
            "real_cut": self.real_cut,
            "measures": [each.model_dump() for each in self.measures],
            "tolerance": TOLERANCE,
            "rounds": self.rounds,
            "passed": self.passed,
            "saved_round": self.saved_round,
            "saved": kept,
            "error": self.error,
        }
        try:
            return file_store.save(
                self._name("record.json"), json.dumps(record, indent=1, default=str).encode()
            )
        except Exception:
            logger.exception("Job %s: the look test record couldn't be saved", self.job.pk)
            return ""


def differences(
    name: str, compared: Compared, measures: list[Measure]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Code decides, not the comparer: each part it found different, and each measure read
    more than TOLERANCE away from the real one, relative, is a difference. A measure it didn't
    read counts as none."""
    found = [
        f"{name}: {PART_LABELS[part]}: {getattr(compared, part).what_differs}"
        for part in COMPARED_PARTS
        if not getattr(compared, part).same
    ]
    read = {_measure_key(each.name): each.share for each in compared.measures}
    shares = []
    for wanted in measures:
        drawn = read.get(_measure_key(wanted.name))
        off = round(abs(drawn - wanted.share) / wanted.share, 6) if drawn is not None else None
        shares.append({"name": wanted.name, "real": wanted.share, "drawn": drawn, "off": off})
        if off is not None and off > TOLERANCE:
            found.append(
                f"{name}: {wanted.name} reads {drawn:.2f} on the test picture, "
                f"{wanted.share:.2f} on the real product ({off:.0%} off)"
            )
    return shares, found


def _measure_key(name: str) -> str:
    return " ".join(name.lower().replace("/", " / ").split())


def _keep_unless_ready(product: Product, parts: LookParts) -> bool:
    """Keep the parts and their look line as ready, never over a look line already ready
    (the owner's correction may have saved one meanwhile). Whether they were kept."""
    with transaction.atomic():
        kept = Product.objects.select_for_update().get(pk=product.pk)
        if kept.product_look_status == READY:
            return False
        _keep(kept, LookParts.model_validate(parts.model_dump()))
        mm = getattr(parts, "longest_side_mm", None)
        if mm is not None:
            # Prototype (#1587): LookParts drops the size; keep it beside the parts.
            kept.product_look_parts = {**kept.product_look_parts, "longest_side_mm": mm}
            kept.save(update_fields=["product_look_parts"])
    return True


def change_part(product: Product, part: str, text: str) -> str:
    """Change one saved part of a ready look line and join the parts again; the others stay
    as they were. Gives the new look line."""
    return change_parts(product, {part: text})


def change_parts(product: Product, changes: dict[str, str]) -> str:
    """Change the named saved parts (each a LookParts field) and join the parts again; every
    part not named stays exactly as it was, and the look line is ready. Gives the new look
    line."""
    with transaction.atomic():
        kept = Product.objects.select_for_update().get(pk=product.pk)
        # A look line that couldn't be written keeps only the parts named.
        parts = saved_parts(kept) or NO_PARTS
        _keep(
            kept,
            parts.model_copy(
                update={part: " ".join(text.split()) for part, text in changes.items()}
            ),
        )
    return look_of(kept)


def part_named(name: str) -> str | None:
    """The LookParts field the Producer named, by its field name or its label, any case and
    spacing; None for a name that is no part."""
    wanted = " ".join(name.replace("_", " ").split()).casefold()
    for part, label in PART_NAMES.items():
        if wanted in (part.replace("_", " "), label.casefold()):
            return part
    return None


def still_to_write(job: Job) -> bool:
    """Whether the look line is being written, or will be written when next needed (blank,
    with real photos in the library)."""
    status = Product.objects.get(pk=job.product_id).product_look_status
    return status == PENDING or (status == "" and bool(real_photos(job)))


def show_with_the_plan(job: Job) -> None:
    """Show the owner the look line once per chat when a plan card is shown: now when it is
    ready, never when it failed. One not written yet is started (a no-op without real photos,
    a wait behind a writer already running) and shown by whoever saves it (`ensure`), so the
    plan card never waits and a worker restart can't lose the message."""
    product = Product.objects.get(pk=job.product_id)
    if _shown(product) or product.product_look_status == FAILED:
        return
    if product.product_look_status == READY:
        _show_or_notice(job)
    else:
        start(job)


def _show_or_notice(job: Job) -> None:
    try:
        _show(job)
    except Exception as error:
        logger.exception("Job %s: the look line wasn't shown to the owner", job.pk)
        notices.post_notice(
            Product.objects.get(pk=job.product_id),
            notices.PRODUCT_LOOK_NOT_SHOWN,
            f"The look line couldn't be shown to the owner: {error or type(error).__name__}",
            Message.Level.PROBLEM,
        )


def _shown_once_planned(job: Job) -> None:
    """Show a look line just saved, when the chat already has a plan card."""
    if job.session_id is not None and PlanCard.objects.filter(session_id=job.session_id).exists():
        _show_or_notice(job)


def _show(job: Job) -> None:
    """Post the look line in the owner's chat, unless the chat was shown it already."""
    with transaction.atomic():
        product = Product.objects.select_for_update().get(pk=job.product_id)
        look = look_of(product)
        if product.session_id is None or not look or _shown(product):
            return
        notices.post_notice(
            product, notices.PRODUCT_LOOK_SHOWN, OWNER_LINE.format(look=look), Message.Level.INFO
        )


def _shown(product: Product) -> bool:
    return any(
        warning.get("kind") == notices.PRODUCT_LOOK_SHOWN.name for warning in product.warnings
    )


def saved_parts(product: Product) -> LookParts | None:
    """The look line's parts as saved, or None before they are written."""
    return (
        LookParts.model_validate(product.product_look_parts) if product.product_look_parts else None
    )


def _keep(product: Product, parts: LookParts) -> None:
    """Save `parts` and the look line they join into, as ready. The look line is always the
    saved parts joined."""
    kept_size = (product.product_look_parts or {}).get("longest_side_mm")
    product.product_look_parts = parts.model_dump()
    if product.product_look_parts.get("longest_side_mm") is None and kept_size is not None:
        # Prototype: a corrected part keeps the measured size (LookParts doesn't carry it).
        product.product_look_parts["longest_side_mm"] = kept_size
    product.product_look = joined(parts)
    product.product_look_status = READY
    product.save(update_fields=["product_look_parts", "product_look", "product_look_status"])


def _failed(product: Product, why: str) -> None:
    Product.objects.filter(pk=product.pk).exclude(product_look_status=READY).update(
        product_look_status=FAILED
    )
    notices.post_notice(
        product,
        notices.PRODUCT_LOOK_FAILED,
        f"The look line couldn't be written, so drawings of the product go without it: {why}",
        Message.Level.PROBLEM,
    )


def clear(product: Product) -> list[str]:
    """Clear the look line of a discarded link together with the rest of that page's state."""
    product.product_look = ""
    product.product_look_parts = {}
    product.product_look_status = ""
    return ["product_look", "product_look_parts", "product_look_status"]
