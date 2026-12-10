"""The look line (prototype #1519): what the product really looks like, written once from the
shop's real photos, kept on the Product beside the Product card, and added by code to every
drawing of the product. The owner sees it with the first plan and can correct it."""

import logging
import threading

from django.db import transaction
from pydantic import BaseModel

from chat.models import Message
from gateway.gateway import call_model, charged_to
from gateway.types import Handoff, Image

from . import job_locks, library, library_items, notices
from .library import LibraryEntry, OwnerPhoto, PagePhoto, TrueCrop
from .models import Job, Product

logger = logging.getLogger(__name__)

PURPOSE = "write_product_look"
PENDING = "pending"
READY = "ready"
FAILED = "failed"
LOOK_LOCK = 17
MOST_PHOTOS = 8
DRAWING_LINE = "What the product looks like in the shop's real photos: {look}"
OWNER_LINE = (
    "How I read your product from its photos (I add this to every picture I draw of it; "
    "tell me if anything is wrong and I'll fix it):\n{look}"
)

INSTRUCTIONS = """Write what this product really looks like, from the shop's real photos shown,
so a picture model that never saw the product can draw it exactly. Say only what the photos
show; never guess. Cover, in plain words:
- its overall shape and proportions;
- each part, and exactly how each part joins the next;
- any part a viewer would expect on this kind of product that this one does not have, said
  plainly (for example "there is no ring between X and Y");
- the size of the main part compared with a part next to it that is always in view (for
  example "about as tall as seven chain links"), plus the real size when the page text gives it;
- material, finish and true colour; when one photo's light tints the product, say which photo
  shows the true colour;
- printed words exactly as written;
- each side the photos show, named (front, back, side); for a side no photo shows, say that no
  photo shows it.
When the page sells a set of different-looking pieces, write one shared line for the set and
then one line per different-looking piece, naming its library photo number.
When the page sells colours or sizes of one product, describe the shape once; the colour comes
from the chosen option's photo.
Write a few compact sentences, no headings, no marketing words."""


class _LookHandoff(Handoff):
    product_url: str
    page_text: str
    real_size: str
    photos: list[str]


class LookLine(BaseModel):
    look: str


def real_photos(job: Job) -> list[LibraryEntry]:
    """The ad's real photos of the product, as they came: page photos and owner photos (never
    a video frame, face-swapped copy or drawn picture), close-ups (product alone) first."""
    items = [
        item
        for item in library_items.originals(job)
        if library_items.is_original_shop_photo(item) and item.kind != "how-to"
    ]
    return sorted(items, key=lambda item: (item.alone != "yes", item.kind != "side", item.number))


def has_face(job: Job, item: LibraryEntry) -> bool:
    photos = job.product.photos
    if isinstance(item.source, PagePhoto):
        photo = photos.filter(position=item.source.photo).first()
    elif isinstance(item.source, OwnerPhoto):
        photo = photos.filter(file=item.source.original).first()
    else:
        return False
    return bool(photo is not None and photo.has_face)


def for_drawing(job: Job, numbers: list[int]) -> tuple[list[LibraryEntry], str]:
    """The originals sent as the product: only real photos among `numbers` (the planned
    product photos), faceless ones when any exist, else every real photo when none of
    `numbers` is real. Gives them, close-ups first, and a note for the report when photos with
    a face had to go (each is cut to its true crop where the library has one: `as_sent`)."""
    real = {item.number: item for item in real_photos(job)}
    chosen = [real[number] for number in dict.fromkeys(numbers) if number in real]
    if not chosen:
        chosen = list(real.values())[:3]
    faceless = [item for item in chosen if not has_face(job, item)]
    if faceless:
        return _ordered(faceless), ""
    if not chosen:
        return [], ""
    note = (
        "Every real photo of the product shows a face, so photos "
        f"{', '.join(str(item.number) for item in chosen)} went as the product, cropped to "
        "the product where the library had a crop."
    )
    return _ordered(chosen), note


def as_sent(job: Job, item: LibraryEntry) -> LibraryEntry:
    """A real photo as it goes as the product: itself, or its true crop when it shows a face
    and the library holds the crop. Never face-swapped or redrawn."""
    if not has_face(job, item):
        return item
    if isinstance(item.source, PagePhoto):
        from . import side_photos

        answer = side_photos.answer_of(job)
        if answer is not None:
            made = side_photos.true_crop(job, item, side_photos.box_of(answer, item.number))
            if isinstance(made, LibraryEntry):
                return made
    return next(
        (
            each
            for each in library.library_of(job)
            if isinstance(each.source, TrueCrop) and each.source.of == item.number
        ),
        item,
    )


def _ordered(items: list[LibraryEntry]) -> list[LibraryEntry]:
    return sorted(items, key=lambda item: (item.alone != "yes", item.kind != "side"))


def look_of(product: Product) -> str:
    return product.product_look.strip()


def drawing_line(job: Job) -> str:
    look = look_of(job.product)
    return DRAWING_LINE.format(look=look) if look else ""


def start(job: Job) -> None:
    """Write the look line in the background once the page's photos are in the library."""
    product = job.product
    if product.product_look_status:
        return
    Product.objects.filter(pk=product.pk, product_look_status="").update(
        product_look_status=PENDING
    )

    def work() -> None:
        from .threads import closing_its_connection

        try:
            closing_its_connection(ensure, job)
        except Exception:
            logger.exception("Job %s: the look line write stopped", job.pk)

    threading.Thread(target=work, daemon=True, name="product-look").start()


def ensure(job: Job) -> str:
    """The look line, written now when it isn't yet (a drawing needs it). A failure never
    blocks: drawings go without it, with a developer notice."""
    with job_locks.one_at_a_time(LOOK_LOCK, str(job.product_id)):
        product = Product.objects.get(pk=job.product_id)
        if product.product_look_status in (READY, FAILED):
            return look_of(product)
        photos = real_photos(job)[:MOST_PHOTOS]
        if not photos:
            _failed(product, "no real photo of the product is in the library")
            return ""
        handoff = _LookHandoff(
            product_url=product.product_url,
            page_text=(product.page_text_full or product.page_text)[:6000],
            real_size=product.real_size,
            photos=[library_items.library_line(item) for item in photos],
        )
        images = [Image(f"Library photo {item.number}", item.file) for item in photos]
        try:
            with charged_to(None):
                answer = call_model(
                    job=job,
                    purpose=PURPOSE,
                    instructions=INSTRUCTIONS,
                    handoff=handoff,
                    output=LookLine,
                    images=images,
                    pay_once=True,
                )
        except Exception as error:
            _failed(product, str(error))
            return ""
        look = " ".join(answer.look.split())
        with transaction.atomic():
            kept = Product.objects.select_for_update().get(pk=product.pk)
            if kept.product_look_status != READY:
                kept.product_look = look
                kept.product_look_status = READY
                kept.save(update_fields=["product_look", "product_look_status"])
            return look_of(kept)


def _failed(product: Product, why: str) -> None:
    Product.objects.filter(pk=product.pk).update(product_look_status=FAILED)
    notices.post_notice(
        product,
        notices.PRODUCT_LOOK_FAILED,
        f"The look line couldn't be written, so drawings go without it: {why}",
        Message.Level.PROBLEM,
    )


def correct(product: Product, look: str) -> None:
    """The owner's correction, as the Producer wrote it: kept as is (no check yet, #1519)."""
    Product.objects.filter(pk=product.pk).update(
        product_look=" ".join(look.split()), product_look_status=READY
    )


def show_owner(job: Job) -> None:
    """Post the look line in the chat once, with the first plan."""
    product = Product.objects.get(pk=job.product_id)
    if product.product_look_status not in (READY, FAILED):
        ensure(job)
        product.refresh_from_db()
    look = look_of(product)
    session = job.session
    if not look or session is None:
        return
    if session.messages.filter(text__startswith=OWNER_LINE.split("\n", 1)[0]).exists():
        return
    notices.post_notice(
        product, notices.PRODUCT_LOOK_SHOWN, OWNER_LINE.format(look=look), Message.Level.INFO
    )
