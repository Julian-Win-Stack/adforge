"""The page panel: when the product page can't be read from its link, the shop owner pastes
the page's text and attaches its photos, and sends them in one message. Code, not a model,
keeps them as the page, before the producer works: the page check judges the pasted text as
it would a page read from the link; a page that passes is kept with the photos as the
product photos, the chat says so in one line, and the producer is told in a system note, so
it plans as after a normal read. A page that fails keeps nothing, and the chat says
why, so the shop owner can paste it again.

A link pasted there instead of a page's words is read like a link sent in the chat, and the
photos sent with it are kept as product photos beside the page's own. Photos sent with a
paste that arrives once the page is already read are kept too.

The owner is the source of what they pasted (ADR 0002's user-source rule), so it is the page
every later check reads. The pasted message itself is never given to a model as something
said in the chat: it is the page now."""

import re
from dataclasses import dataclass

from django.db import transaction
from django.db.models import QuerySet

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat import messages, waiting_messages
from chat.models import Attachment, Message, Session
from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter, UnusableReply
from jobs import notices, page, page_text, photos, product_card
from jobs.library_items import add_kept_photos
from jobs.models import Job
from jobs.notices import post_notice
from jobs.work import (
    check_page,
    filter_page_text,
    keep_attached_photo,
    keep_page,
    note_face,
)

from . import page_video_watch, producer_page
from .models import SystemNote
from .owner_links import owner_web_links
from .producer import FEWEST_SURE_PHOTOS, listed_numbers

# Why a pasted page that could not be checked is refused.
CHECK_FAILED = "I couldn't check it, so nothing was kept. Send it again."


def take_pastes(session: Session) -> None:
    """Keep each page the shop owner pasted in the page panel that code hasn't looked at
    yet, oldest first, or say why it can't be used."""
    for message in unlooked_at(session).order_by("seq"):
        _take(message)


def unlooked_at(session: Session) -> QuerySet[Message]:
    """The pages the shop owner pasted in the page panel that code hasn't looked at yet."""
    return session.messages.filter(role=Message.Role.USER, pasted_page=True, pasted_page_result="")


@dataclass(frozen=True)
class _Sent:
    """The photos sent with a paste."""

    # Each photo once: a copy of one before it is left out.
    photos: list[Attachment]
    # Those of them that aren't product photos already, each with its Face note.
    new: list[tuple[Attachment, bool]]


@dataclass(frozen=True)
class _Kept:
    """A pasted page that passed its check, and what is kept of it."""

    download: page.Download
    product_page: page.ProductPage
    text: page_text.FilteredPage
    sent: _Sent


def _take(message: Message) -> None:
    taken = waiting_messages.take_pasted_page(message)
    if taken is None:
        return
    message = taken
    job = message.session.jobs.select_related("product").first()
    if job is None:
        raise Job.DoesNotExist("No ad is waiting for this pasted page.")
    attached = list(message.attachments.filter(kind=Attachment.Kind.PICTURE))
    if job.product.page_html_key:
        _keep_photos_only(job, message, _sent(job, attached))
        return
    link = _the_link_in(message.text)
    if link is not None and _nothing_but(link, message.text):
        _read_link(job, message, link, _sent(job, attached))
        return
    # The pasted text stands in for the page at the shop's link, with its photos.
    download = page.Download(
        final_url=job.product.product_url,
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
    )
    try:
        check = check_page(job, download, product_page)
        if check.decision == "unreadable":
            if link is not None:
                _read_link(job, message, link, _sent(job, attached))
                return
            _refuse(job, message, check.reason)
            return
        product_card.start(job, product_page.text, pasted=True)
        text = filter_page_text(job, download, product_page, record=None)
        sent = _sent(job, attached)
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
    _keep(job, message, _Kept(download, product_page, text, sent))
    # The shop owner's photos join the job's library, each labelled as a photo the picker
    # never saw.
    add_kept_photos(job)


def _sent(job: Job, attached: list[Attachment]) -> _Sent:
    """The photos sent with a paste, told from the product photos already kept, as when the
    shop owner adds the same ones again after a link that couldn't be read. The picker never
    saw a new one, so each is noted on its own."""
    once, kept = photos.Copies(), photos.Copies()
    for photo in job.product.photos.filter(from_video=None, from_customer=False):
        kept.is_new(photo.file, file_store.read(photo.file))
    sent, new = [], []
    for each in attached:
        content = file_store.read(each.file)
        if not once.is_new(each.file, content):
            continue
        sent.append(each)
        if kept.is_new(each.file, content):
            new.append((each, note_face(job, each.file, each.file)))
    return _Sent(sent, new)


def _keep_photos(job: Job, sent: _Sent) -> None:
    for attached, has_face in sent.new:
        keep_attached_photo(job, attached.file, has_face=has_face)


def _the_link_in(text: str) -> str | None:
    """The one web link `text` holds, however often, or None for no link or several."""
    links = set(owner_web_links(text))
    if len(links) != 1:
        return None
    try:
        return page.product_link(links.pop())
    except ValueError:
        return None


def is_only_a_link(text: str) -> bool:
    """Whether the paste is one link and nothing else, which needs no photo with it."""
    link = _the_link_in(text)
    return link is not None and _nothing_but(link, text)


def _nothing_but(link: str, text: str) -> bool:
    """Whether `text` has no words besides `link`."""
    return re.search(r"\w", text.replace(link, " ")) is None


def _read_link(job: Job, message: Message, link: str, sent: _Sent) -> None:
    """Have the page at the pasted `link` read as a link sent in the chat is, and keep the
    photos `sent` with it, whether or not that page can be read. All together, so a worker
    that stops part-way looks at the paste again."""
    with transaction.atomic():
        _keep_photos(job, sent)
        count = len(sent.photos)
        using = ""
        if count:
            using = " and using " + (
                "this photo as a product photo"
                if count == 1
                else f"these {count} photos as product photos"
            )
        _accept(job, message, f"Got it: I'm reading the page from your link{using}.")
        SystemNote.objects.create(
            session_id=message.session_id,
            kind=SystemNote.Kind.PAGE_PASTED,
            text=f"The shop owner sent this link through the page panel: {link}. The app started "
            f"reading it.{_kept_photos_told(message, sent)} Once the page is read, see_page "
            "shows it with its photos.",
        )
        producer_page.read_pasted_link(message, link)


def _keep_photos_only(job: Job, message: Message, sent: _Sent) -> None:
    """Keep the photos of a paste that arrived once the page was already read, as when a link
    sent in the chat was read first, and close the page panel."""
    count = len(sent.photos)
    # Before the paste is marked answered, so a worker that stops part-way takes it again and
    # no photo misses the library.
    with transaction.atomic():
        _keep_photos(job, sent)
    if count:
        add_kept_photos(job)
    with transaction.atomic():
        _accept(
            job,
            message,
            f"Your page is read. I kept your {f'{count} photos' if count > 1 else 'photo'}."
            if count
            else producer_page.PANEL_NOT_NEEDED,
            wants_pasted_page=False,
        )
        if count:
            SystemNote.objects.create(
                session_id=message.session_id,
                kind=SystemNote.Kind.PAGE_PASTED,
                text="The shop owner sent the page panel after the product page was already "
                f"read, so the page stays as it was read.{_kept_photos_told(message, sent)} "
                "Call see_page to see them.",
            )


def _kept_photos_told(message: Message, sent: _Sent) -> str:
    """What the producer is told of the photos kept beside the page's own, or ""."""
    if not sent.photos:
        return ""
    listed = listed_numbers(_owner_numbers(message, sent))
    if len(sent.photos) == 1:
        return f" Owner photo {listed} came with it and is kept as a product photo."
    return f" Owner photos {listed} came with it and are kept as product photos."


def _owner_numbers(message: Message, sent: _Sent) -> list[int]:
    """The numbers the producer knows the paste's kept photos by. The paste has to be marked
    accepted first: a waiting one's photos have no number yet."""
    files = {attached.file for attached in sent.photos}
    return [
        number
        for number, attached in messages.owner_photos(message.session).items()
        if attached.message_id == message.pk and attached.file in files
    ]


def _accept(
    job: Job, message: Message, says: str, *, wants_pasted_page: bool | None = None
) -> None:
    """Say what was done with the paste, on the notice answering it and on the panel's
    message, which closes the page panel."""
    post_notice(
        job,
        notices.PASTE_KEPT,
        says,
        Message.Level.INFO,
        pasted_page_result=messages.PASTE_ACCEPTED,
        wants_pasted_page=wants_pasted_page,
    )
    Message.objects.filter(pk=message.pk).update(pasted_page_result=messages.PASTE_ACCEPTED)


def _refuse(job: Job, message: Message, why: str) -> None:
    """Keep nothing of the pasted page, and say why in the chat, on the panel's message and
    on the notice answering it."""
    with transaction.atomic():
        post_notice(
            job,
            notices.PASTE_REFUSED,
            f"I can't use the page you pasted. {why}",
            Message.Level.PROBLEM,
            pasted_page_result=why,
        )
        Message.objects.filter(pk=message.pk).update(pasted_page_result=why)


def _keep(job: Job, message: Message, kept: _Kept) -> None:
    """Keep the pasted page as the job's page and its photos as product photos, say so in the
    chat, and tell the producer: all together, so a worker that stops part-way keeps none of
    it, and the page is taken again."""
    with page_video_watch.resetting_page(job, replace_gallery=True):
        _keep_photos(job, kept.sent)
        keep_page(job, kept.download, kept.product_page, kept.text, pasted=True)
        count = len(kept.sent.photos)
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
    count = len(kept.sent.photos)
    listed = listed_numbers(_owner_numbers(message, kept.sent))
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
