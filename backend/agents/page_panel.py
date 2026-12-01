"""The page panel: when the product page can't be read from its link, the shop owner pastes
the page's text and attaches its photos, and sends them in one message. Code, not a model,
keeps them as the page, before the producer works: the page check judges the pasted text as
it would a page read from the link; a page that passes is kept with the photos as the
product photos, the chat says so in one line, and the producer is told in a system note, so
it plans as after a normal read. A page that fails keeps nothing, and the chat says
why, so the shop owner can paste it again.

The owner is the source of what they pasted (ADR 0002's user-source rule), so it is the page
every later check reads. The pasted message itself is never given to a model as something
said in the chat: it is the page now."""

from dataclasses import dataclass

from django.db import transaction
from django.db.models import Max, QuerySet

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat import messages, waiting_messages
from chat.models import Attachment, Message, Session
from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter, UnusableReply
from jobs import notices, page, photos, product_card
from jobs.library_items import add_kept_photos
from jobs.models import Job
from jobs.notices import post_notice
from jobs.work import (
    PageCopy,
    check_page,
    copy_page_text,
    keep_attached_photo,
    keep_page,
    note_face,
)

from .models import SystemNote
from .producer import FEWEST_SURE_PHOTOS, listed_numbers

# Why a pasted page whose check or copy couldn't be finished isn't used.
CHECK_FAILED = "I couldn't check it, so nothing was kept. Send it again."
# Why one sent after the page was already kept isn't.
ALREADY_KEPT = "The product's page is already read."


def take_pastes(session: Session) -> None:
    """Keep each page the shop owner pasted in the page panel that code hasn't looked at
    yet, oldest first, or say why it can't be used."""
    for message in unlooked_at(session).order_by("seq"):
        _take(message)


def unlooked_at(session: Session) -> QuerySet[Message]:
    """The pages the shop owner pasted in the page panel that code hasn't looked at yet."""
    return session.messages.filter(role=Message.Role.USER, pasted_page=True, pasted_page_result="")


@dataclass(frozen=True)
class _Kept:
    """A pasted page that passed its check, and what is kept of it."""

    download: page.Download
    product_page: page.ProductPage
    text: PageCopy
    # Each new photo's attachment, with its Face note: a copy of one before it is left out.
    photos: list[tuple[Attachment, bool]]


def _take(message: Message) -> None:
    taken = waiting_messages.take_pasted_page(message)
    if taken is None:
        return
    message = taken
    job = message.session.jobs.select_related("product").first()
    if job is None:
        raise Job.DoesNotExist("No ad is waiting for this pasted page.")
    if job.page_html_key:
        _refuse(job, message, ALREADY_KEPT, read=True)
        return
    attached = list(message.attachments.filter(kind=Attachment.Kind.PICTURE))
    # The pasted text stands in for the page at the shop's link, with its photos.
    download = page.Download(
        final_url=job.product_url,
        content=message.text.encode(),
        content_type="text/plain",
        charset="utf-8",
    )
    product_page = page.ProductPage(
        text=message.text,
        words=message.text,
        declared="",
        photo_urls=[each.file for each in attached],
        name="",
        description="",
    )
    try:
        check = check_page(job, download, product_page)
        if check.decision == "unreadable":
            _refuse(job, message, check.reason)
            return
        product_card.start(job, product_page.text, pasted=True)
        text = copy_page_text(job, download, product_page, record=None)
        copies = photos.Copies()
        new = [each for each in attached if copies.is_new(each.file, file_store.read(each.file))]
        # The shop owner's photo was never seen by the picker, so it is noted on its own.
        noted = [(each, note_face(job, each.file, each.file)) for each in new]
    except (UnusableReply, OutsideServiceDown, BlockedBySafetyFilter, AnswerTookTooLong) as error:
        # Left unanswered, the paste would be taken again on every message the shop owner
        # sends, and stop the chat each time: it is answered, and they send it again.
        post_notice(
            job,
            notices.PASTE_NOT_CHECKED,
            f"Checking the page the shop owner pasted failed ({error}), so nothing was kept; "
            "they are asked to send it again.",
            Message.Level.PROBLEM,
        )
        _refuse(job, message, CHECK_FAILED)
        return
    _keep(job, message, _Kept(download, product_page, text, noted))
    # The shop owner's photos join the job's library, each labelled as a photo the picker
    # never saw.
    add_kept_photos(job)


def _refuse(job: Job, message: Message, why: str, *, read: bool = False) -> None:
    """Keep nothing of the pasted page, and say why in the chat, on the panel's message and
    on the notice answering it. For a page already `read`, as when a worker stopped before
    the chat was told, the notice also closes the page panel."""
    with transaction.atomic():
        post_notice(
            job,
            notices.PASTE_REFUSED,
            f"I can't use the page you pasted. {why}",
            Message.Level.INFO if read else Message.Level.PROBLEM,
            pasted_page_result=why,
            wants_pasted_page=False if read else None,
        )
        Message.objects.filter(pk=message.pk).update(pasted_page_result=why)


def _keep(job: Job, message: Message, kept: _Kept) -> None:
    """Keep the pasted page as the job's page and its photos as product photos, say so in the
    chat, and tell the producer: all together, so a worker that stops part-way keeps none of
    it, and the page is taken again."""
    with transaction.atomic():
        position = job.photos.aggregate(last=Max("position"))["last"] or 0
        for offset, (attached, has_face) in enumerate(kept.photos, 1):
            keep_attached_photo(job, position + offset, attached.file, has_face=has_face)
        keep_page(job, kept.download, kept.product_page, kept.text, pasted=True)
        count = len(kept.photos)
        job.product.photo_worry = (
            f"only {count} product photo was sent with the pasted page."
            if count < FEWEST_SURE_PHOTOS
            else ""
        )
        job.product.save(update_fields=["photo_worry"])
        wants_more = count == 0
        post_notice(
            job,
            notices.PASTE_WANTS_PHOTOS if wants_more else notices.PASTE_KEPT,
            "Got it: I'm using your text as the page and "
            + (
                "this photo as the product photo."
                if count == 1
                else f"these {count} photos as the product photos."
            ),
            Message.Level.INFO,
            pasted_page_result=messages.PASTE_ACCEPTED,
            wants_more_photos=count == 0,
        )
        Message.objects.filter(pk=message.pk).update(pasted_page_result=messages.PASTE_ACCEPTED)
        SystemNote.objects.create(
            session_id=message.session_id,
            kind=SystemNote.Kind.PAGE_PASTED,
            text=_told(message, kept),
        )


def _told(message: Message, kept: _Kept) -> str:
    """What the producer is told of the pasted page kept: what it was given, which owner
    photos are the product photos; any clear product photo is enough to plan."""
    count = len(kept.photos)
    files = {attached.file for attached, _ in kept.photos}
    listed = listed_numbers(
        [
            number
            for number, attached in messages.owner_photos(message.session).items()
            if attached.message_id == message.pk and attached.file in files
        ]
    )
    told = (
        f"The shop owner sent the product page's text ({len(message.text.split())} words) and "
        f"{count} photo{'s' if count != 1 else ''} through the page panel, as the page couldn't "
        "be read from its link. The page is read: their text is the page text, and owner "
        f"photo{'s' if count != 1 else ''} {listed} {'are' if count != 1 else 'is'} the "
        f"product photo{'s' if count != 1 else ''}. Call see_page to read the page and see "
        "its photos."
    )
    if count < FEWEST_SURE_PHOTOS:
        told += (
            f" The photos are in doubt: only {count} product photo was sent. Call see_page, "
            "then plan with the photos that clearly show the product."
        )
    return told
