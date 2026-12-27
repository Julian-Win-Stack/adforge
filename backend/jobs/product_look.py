"""The look line: what the product really looks like, written once per product from the
shop's real photos and proportions measured on one enlarged cut of the product, and added by
code to every drawing of the product (ADR 0030)."""

import io
import logging
import re
import time
from collections.abc import Iterable
from contextvars import copy_context
from dataclasses import dataclass
from itertools import zip_longest

import PIL.Image
import PIL.ImageOps
from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet
from pydantic import BaseModel, Field

from adforge import file_store
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from chat.models import Message, Session
from gateway.gateway import call_model, charged_to
from gateway.types import Handoff, Image

from . import (
    body_measure,
    job_locks,
    joined_pages,
    library_items,
    listing_size,
    notices,
    page,
    product_card,
    product_options,
    real_pictures,
    rough_product_size,
    tiny_product,
)
from .library import LibraryEntry, LookFrame, library_of
from .models import Job, PlanCard, ProducedItem, Product, SceneStep
from .threads import BackgroundPool, closing_its_connection

logger = logging.getLogger(__name__)

PURPOSE = "write_product_look"
MEASURE_PURPOSE = "pick_measuring_photo"
# The drawn product found in a picture (agents.scene_agent.product_redraw.find and others).
BOX_PURPOSE = "find_drawn_product"
PENDING = "pending"
READY = "ready"
FAILED = "failed"
SIZE_PENDING = "pending"
SIZE_DONE = "done"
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
LONGEST_SIDE_RULE = """\
- longest_side_mm: the main part's longest side in millimetres, as a number, from the page's
  size or a size the photos make plain; null when neither says. Count only a length of the
  whole main part itself. A chain's, cord's or strap's length, a band's or wire's thickness,
  a weight, a capacity, a clothing size, packaging or a count is never its size. A set of
  sizes the buyer picks from is not one size."""

MEASURE_INSTRUCTIONS = """These are the shop's real photos of one product. Pick the measuring
photo: the one that shows the product largest and sharpest, front on, in its true colour. Give
its library number and a tight box around the whole product in it (left, top, right, bottom as
shares of the photo's width and height, 0 to 1)."""

WRITER_INSTRUCTIONS = f"""Write what this product really looks like, so a picture model that never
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
{LONGEST_SIDE_RULE}

Word rules: no soft or sales words (dainty, delicate, elegant, sleek and the like). For every
shape fact say what it is and what it is not ("short and chunky, not slim"). Only what the
photos and the page give; never a guess written as a fact. Short sentences, no headings.

When the page sells a set of different-looking pieces, describe the set once and each
different-looking piece in its own sentence naming its library photo number. When the page
sells colours or sizes of one product, describe the shape once; the colour comes from the
chosen option's photo. When the photos show several options (each photo line names its
option), colour_and_material gives the material and says that each option's colour is taken
from that option's photo; never give one option's colour as the product's colour."""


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

_writing = BackgroundPool(max_workers=2, name="product-look", resumable=True)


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


class Found(BaseModel):
    box: Box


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
    """The real pictures of every option, excluding how-to pictures. Photos come before
    frames, then the product alone first, then side views, then by library number."""
    items = [
        item
        # Every option's photos: the look line is one per product, shared by ads of any option.
        for item in library_items.originals_in(job, library_of(job), option="")
        if library_items.is_original_shop_photo(item) and item.kind != "how-to"
    ]
    return sorted(
        items,
        key=lambda item: (
            isinstance(item.source, LookFrame),
            item.alone != "yes",
            item.kind != "side",
            item.number,
        ),
    )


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
    """Write the look line in the background once the page's photos and look frames are in
    the library. The page watch starts the write when it finishes. A blank or pending look
    can be started again; one already ready or failed is not."""
    from agents.page_video_watch import in_progress

    product = Product.objects.get(pk=job.product_id)
    if product.product_look_status == FAILED or in_progress(job):
        return
    if product.product_look_status == READY and product.longest_side_status != SIZE_PENDING:
        return
    if product.product_look_status != READY and not real_photos(job):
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
    """The look line, written once per product after the page video watch settles. A caller
    during the watch can carry on without a look line. A failure sets the status to failed
    with a developer notice, and drawings go without a look line."""
    from agents.page_video_watch import in_progress

    with job_locks.one_at_a_time(job_locks.PRODUCT_LOOK_LOCK, str(job.product_id)):
        product = Product.objects.get(pk=job.product_id)
        if product.product_look_status == FAILED:
            return look_of(product)
        if in_progress(job):
            return look_of(product)
        if product.product_look_status != READY:
            _write_look(job, product)

    product = Product.objects.get(pk=job.product_id)
    if product.product_look_status == READY:
        _shown_once_planned(job)
        _finish_size(job, product)
    return look_of(product)


def _write_look(job: Job, product: Product) -> None:
    product = _after_the_card(product)
    if product.product_card_status == product_card.PENDING:
        notices.post_notice(
            product,
            notices.PRODUCT_LOOK_WITHOUT_CARD,
            f"The Product card was still being written after {CARD_WAIT_SECONDS} s, so the "
            "look line is written without the card's real size.",
            Message.Level.INFO,
        )
    photos = _writers_photos(job, product)
    if not photos:
        _failed(product, "no real photo of the product is in the library")
        return
    try:
        with charged_to(None):
            written = write(job, product, photos)
    except Exception as error:
        logger.exception("Job %s: the look line couldn't be written", job.pk)
        _failed(product, str(error) or type(error).__name__)
        return
    _keep_unless_ready(product, written.parts)


def _writers_photos(job: Job, product: Product) -> list[LibraryEntry]:
    """The real photos the writer sees, at most MOST_PHOTOS; of a joined product, taken from
    each piece in turn, so every piece is seen."""
    photos = real_photos(job)
    pieces = joined_pages.pieces_of(product)
    if not pieces:
        return photos[:MOST_PHOTOS]
    in_turn = [
        item
        for row in zip_longest(*joined_pages.by_piece(pieces, photos))
        for item in row
        if item is not None
    ]
    return in_turn[:MOST_PHOTOS]


def write_for_every_piece(job: Job) -> bool:
    """Write the look line again from photos of every piece of a joined product, over the
    saved one, the size left as it is; whether it is now written. A failure keeps the look
    line there was, with a notice. Run again after it was saved, it pays for nothing."""
    with job_locks.one_at_a_time(job_locks.PRODUCT_LOOK_LOCK, str(job.product_id)):
        product = Product.objects.get(pk=job.product_id)
        photos = _writers_photos(job, product)
        joined = {number for each in joined_pages.pages_of(product) for number in each.photos}
        seen = sorted(item.number for item in photos if item.number in joined)
        done = {number for each in joined_pages.pages_of(product) for number in each.look_photos}
        if seen and set(seen) == done:
            return True
        try:
            if not photos:
                raise ValueError("no real photo of the product is in the library")
            with charged_to(None):
                written = write(job, product, photos)
        except Exception as error:
            logger.exception("Job %s: the joined look line couldn't be written", job.pk)
            why = str(error) or type(error).__name__
            if product.product_look_status == READY:
                notices.post_notice(
                    product,
                    notices.PRODUCT_LOOK_FAILED,
                    "The look line couldn't be written again for the joined page, so it stays "
                    f"as it was: {why}",
                    Message.Level.PROBLEM,
                )
            else:
                _failed(product, why)
            return False
        with transaction.atomic():
            kept = Product.objects.select_for_update().get(pk=product.pk)
            if kept.product_look_status != READY and _of_the_page(product, [written.measuring]):
                _take_size(kept, written.parts)
            _keep(kept, _look_parts(written.parts))
            kept.joined_pages = [
                each.model_copy(
                    update={"look_photos": [n for n in each.photos if n in seen]}
                ).model_dump()
                for each in joined_pages.pages_of(kept)
            ]
            kept.save(update_fields=["joined_pages"])
    return True


def _finish_size(job: Job, product: Product) -> None:
    if product.longest_side_status != SIZE_PENDING:
        return
    with job_locks.try_one_at_a_time(job_locks.PRODUCT_SIZE_LOCK, str(product.pk)) as available:
        if not available:
            return
        product.refresh_from_db()
        if product.longest_side_status != SIZE_PENDING:
            return
        try:
            if not listing_size.keep(job, product) and not _size_from_photos(job):
                return
        except Exception as error:
            logger.exception("Product %s: the size read stopped", product.pk)
            notices.post_once(
                product, notices.PRODUCT_SIZE_FAILED, f"The size read stopped: {error}"
            )
        Product.objects.filter(
            pk=product.pk, page_html_key=product.page_html_key, longest_side_status=SIZE_PENDING
        ).update(longest_side_status=SIZE_DONE)


def _pending_sizes() -> QuerySet[Job]:
    """One ad of each shown product whose size read hasn't finished."""
    return (
        Job.with_dropped.filter(
            product__longest_side_status=SIZE_PENDING, session__deleted_at__isnull=True
        )
        .select_related("product")
        .order_by("product_id", "number")
        .distinct("product_id")
    )


def resume_interrupted() -> None:
    """Resume size work for the shown products whose look lines are already ready."""
    jobs = _pending_sizes()
    for job in jobs.iterator():
        start(job)


def resume_lost_sizes() -> None:
    """Resume the size reads no worker is working on, while other workers may be alive. One that
    waits for the page's customer photos is left to them (`resume_after_customer_photos`)."""
    from agents import page_customer_photos

    jobs = _pending_sizes()
    if settings.CUSTOMER_PHOTOS:
        jobs = jobs.exclude(
            product__in=page_customer_photos.accepted_runs()
            .filter(status__in=page_customer_photos.ACTIVE)
            .values("product")
        )
    for job in jobs.iterator():
        key = str(job.product_id)
        if not (
            job_locks.in_use(job_locks.PRODUCT_LOOK_LOCK, key)
            or job_locks.in_use(job_locks.PRODUCT_SIZE_LOCK, key)
        ):
            start(job)


def resume_after_customer_photos(job: Job) -> None:
    """Restart a size read deferred for customer photos, after its current attempt leaves."""
    try:
        with job_locks.one_at_a_time(job_locks.PRODUCT_SIZE_LOCK, str(job.product_id)):
            pending = Product.objects.filter(
                pk=job.product_id, longest_side_status=SIZE_PENDING
            ).exists()
        if pending:
            start(job)
    except Exception as error:
        logger.exception("Product %s: its deferred size read could not be resumed", job.product_id)
        notices.post_once(
            job,
            notices.PRODUCT_SIZE_FAILED,
            f"The size read could not resume after the customer photos finished ({error}). "
            "It stays pending for the next drawing or the every-minute check.",
        )


def _size_from_photos(job: Job) -> bool:
    """Return false if the remaining photo-based size read has to be resumed later."""
    from agents import page_customer_photos

    product = Product.objects.get(pk=job.product_id)
    if product.longest_side_mm is not None:
        return True
    run = (
        page_customer_photos.accepted_runs()
        .filter(product_id=job.product_id)
        .select_related("job")
        .first()
        if settings.CUSTOMER_PHOTOS
        else None
    )
    shop = _of_the_page(product, real_photos(job))
    # A shared product can be sized before and after the run by different ads. Use its
    # page-reading job for the worn-photo receipts on both attempts.
    reader = run.job if run is not None else job
    source = tiny_product.FROM_PHOTOS
    customers: list[LibraryEntry] = []
    from_customer = False
    with charged_to(None):
        read = body_measure.size_from_photos(reader, shop)
        if read is None:
            if (
                run is not None
                and page_customer_photos.accepted_runs()
                .filter(pk=run.pk, status__in=page_customer_photos.ACTIVE)
                .exists()
            ):
                return False
            customers = real_pictures.customer_photos(job, option="")
            if customers:
                read = body_measure.size_from_photos(reader, customers)
                from_customer = read is not None
        if read is None:
            source = tiny_product.FROM_BESIDE
            read = rough_product_size.size_from_photos(reader, shop)
            if read is None and customers:
                read = rough_product_size.size_from_photos(reader, customers)
                from_customer = read is not None
        if read is None:
            rough_product_size.keep_guess(reader, product)
            return True
    mm, record = read
    with transaction.atomic():
        kept = Product.objects.select_for_update().get(pk=job.product_id)
        if (
            kept.longest_side_mm is not None
            or kept.longest_side_status != SIZE_PENDING
            or kept.page_html_key != product.page_html_key
        ):
            return True
        kept.longest_side_mm = mm
        kept.longest_side_from = source
        kept.longest_side_photos = (
            [{**attempt, "customer": True} for attempt in record] if from_customer else record
        )
        kept.save(update_fields=["longest_side_mm", "longest_side_from", "longest_side_photos"])
        if from_customer:
            notices.post_notice(
                kept,
                notices.CUSTOMER_PHOTO_SIZE_SOURCE,
                f"The {source} size read used a customer's photo and measured {mm:g} mm.",
                Message.Level.INFO,
            )
    return True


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


def _written(
    job: Job,
    product: Product,
    photos: list[LibraryEntry],
    measuring: LibraryEntry,
    cut: str,
    *,
    whole: bool,
) -> Written:
    shown = (
        f"Measuring photo (library photo {measuring.number}, whole, enlarged: the product "
        "couldn't be boxed)"
        if whole
        else f"Measuring cut (library photo {measuring.number}, enlarged)"
    )
    handoff = _LookHandoff(
        product_url=product.product_url,
        page_text=page.for_model(product.page_text_full or product.page_text)
        + joined_pages.added_words(product),
        real_size=product.real_size,
        photos=[library_items.library_line(item) for item in photos],
        options=product_options.shown_names(job),
        measuring_photo=measuring.number,
        measuring_cut=cut,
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


def cut(key: str, box: Box, name: str) -> str:
    """The picture at `key` cut at `box` with a small margin, scaled so its longest side is
    MEASURING_SIDE, saved as `name`."""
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
    return _scaled(piece, name)


def _scaled(picture: PIL.Image.Image, name: str) -> str:
    """`picture` scaled so its longest side is MEASURING_SIDE."""
    scale = MEASURING_SIDE / max(picture.size)
    size = (max(1, round(picture.width * scale)), max(1, round(picture.height * scale)))
    data = io.BytesIO()
    picture.resize(size, PIL.Image.Resampling.LANCZOS).save(data, format="PNG")
    return file_store.save(name, data.getvalue())


def _keep_unless_ready(product: Product, written: WrittenLook) -> None:
    """Keep the written parts, their look line and the size as ready, never over a look line
    already ready (the owner's correction may have saved one meanwhile)."""
    with transaction.atomic():
        kept = Product.objects.select_for_update().get(pk=product.pk)
        if kept.product_look_status == READY:
            return
        _take_size(kept, written)
        _keep(kept, _look_parts(written))


def _of_the_page(product: Product, photos: list[LibraryEntry]) -> list[LibraryEntry]:
    """Of a joined product, the photos of the chat's own page's piece: the saved size is its."""
    pieces = joined_pages.pieces_of(product)
    return joined_pages.by_piece(pieces, photos)[0] if pieces else photos


def _take_size(product: Product, written: WrittenLook) -> None:
    if product.longest_side_mm is None:
        product.longest_side_mm = written.longest_side_mm
    product.longest_side_status = SIZE_DONE if product.longest_side_mm is not None else SIZE_PENDING


def _look_parts(written: WrittenLook) -> LookParts:
    return LookParts.model_validate(written.model_dump(include=set(LookParts.model_fields)))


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
    """Save `parts` and the look line they join into, as ready, with the size as it is on
    `product`. The look line is always the saved parts joined."""
    product.product_look_parts = parts.model_dump()
    product.product_look = joined(parts)
    product.product_look_status = READY
    product.save(
        update_fields=[
            "product_look_parts",
            "product_look",
            "product_look_status",
            "longest_side_mm",
            "longest_side_status",
        ]
    )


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
    product.longest_side_mm = None
    product.longest_side_from = ""
    product.longest_side_range_mm = []
    product.longest_side_guess_mm = None
    product.longest_side_status = ""
    product.longest_side_photos = []
    return [
        "product_look",
        "product_look_parts",
        "product_look_status",
        "longest_side_mm",
        "longest_side_from",
        "longest_side_range_mm",
        "longest_side_guess_mm",
        "longest_side_status",
        "longest_side_photos",
    ]
