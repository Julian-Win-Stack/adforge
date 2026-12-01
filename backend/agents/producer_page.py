"""Read the product page and keep the owner's product photos and card corrections."""

import re
from typing import Literal

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, field_validator

from adforge.retry import OutsideServiceDown
from chat import messages
from chat.models import Message
from gateway.types import UnusableReply
from jobs import (
    firecrawl,
    notices,
    page,
    page_branding,
    photos,
    product_card,
    product_options,
    step_lines,
)
from jobs.library_items import add_kept_photos
from jobs.models import Job, ProducedItem, Product
from jobs.notices import post_notice
from jobs.page_source import SavedPageMissing
from jobs.work import (
    DECLARED_INSTEAD,
    SkippedPhoto,
    copy_and_pick,
    keep_attached_photo,
    keep_page,
    note_face,
    read_and_check_page,
    save_photos,
)

from . import (
    hard_list,
    page_for_producer,
    page_video_watch,
)
from .loop import Failed, Refused, Tool, ToolResult
from .models import ToolCall
from .producer_common import (
    _owner_photos,
    _page_read,
    _product_has_plan,
    _product_job,
    _with_product_page,
    listed_numbers,
    normalised_note,
)

# What the chat shows the shop owner when the product page can't be read: plain words, as
# the technical reason is the producer's, in its tool's result.
PAGE_NOT_OPENED = (
    "I couldn't open your product page from its link. Paste its text and photos in the panel "
    "below, or send another link."
)


PAGE_TEXT_UNUSABLE = "Your product page opened, but I can't use its text."


# What follows why, when the page opened but its text can't be used.
PASTE_OR_LINK = "Paste its text and photos in the panel below, or send another link."


# What the producer is told when the product page can't be read, after why: the chat has asked
# the shop owner for the page panel (ADR 0006).
PASTE_IN_THE_PANEL = (
    "The chat has shown the shop owner why and opened a panel under it where they can paste "
    "the page's text and attach its photos. Tell them in one line that the page can't be read, "
    "and that they can paste its text and attach its photos in the panel below, or send a "
    "working link to the product's own page."
)


# What the shop owner is told when a page is read while the page panel is open.
PANEL_NOT_NEEDED = "The page from your new link was read, so there's no need to paste it."


_CARD_LINE_WORDS: dict[product_card.CardLine, str] = {
    "name": "(?:product )?name",
    "brand": "brand(?: name)?",
    "real_size": "(?:real )?size|dimensions|measurements",
    "behaviour": "(?:physical )?behaviou?r|how (?:it|the product) behaves",
}


def _owner_wants_card_line_cleared(line: product_card.CardLine, quote: str) -> bool:
    subject = rf"(?:(?:the|its) )?(?:{_CARD_LINE_WORDS[line]})(?: line| field)?"
    return bool(
        re.fullmatch(
            rf"(?:please )?(?:(?:remove|clear|omit|leave out) {subject}|"
            rf"(?:leave|keep) {subject} blank|"
            rf"{subject} (?:is unknown|isn't known|is not known|are unknown)|"
            rf"(?:i|we) (?:don't|do not) know {subject})[.!]?",
            quote.casefold().replace("’", "'"),
        )
    )


class CorrectProductCard(Tool):
    """Correct one Product card line for every ad in the chat when the shop owner says it is wrong.
    Costs nothing."""

    name = "correct_product_card"

    line: product_card.CardLine = Field(description="The one Product card line to correct.")
    value: str = Field(
        description="The exact replacement words from the owner's quote, including units. Use an "
        "empty string when the owner asks to clear this line or says it is unknown."
    )
    owner_quote: str = Field(
        description="The exact clause in the shop owner's message that states the corrected fact "
        "for this line or asks to clear it."
    )
    replaces: str | None = Field(
        default=None,
        description="The exact old words on this line that the new words replace. Use null to "
        "replace or clear the whole line.",
    )

    def run(self, call: ToolCall) -> str:
        value = normalised_note(self.value)
        self._check_owner_words(call, value)
        product = Product.objects.filter(session=call.session).first()
        if product is None:
            raise Refused("read the product page before correcting its card.")
        replaces = None if self.replaces is None else normalised_note(self.replaces)
        with transaction.atomic():
            try:
                kept = product_card.correct(product, self.line, value, replaces=replaces)
            except product_card.CorrectionError as error:
                raise Refused(str(error)) from error
            if kept is None:
                raise Refused("read the product page before correcting its card.")
            result = f"Corrected the Product card.\n\n{product_card.for_producer(kept)}".strip()
            # Settle the successful reply after a restart even if the owner has paused meanwhile.
            call.result = result
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
            return result

    def _check_owner_words(self, call: ToolCall, value: str) -> None:
        quote = normalised_note(self.owner_quote)
        if call.read_up_to is None:
            raise Refused("quote the shop owner's correction from a message you already read.")
        owner = call.session.messages.filter(
            role=Message.Role.USER, pasted_page=False, seq__lte=call.read_up_to
        ).order_by("-seq")
        if not any(
            next(product_card.literal_fragments(normalised_note(text), quote), None) is not None
            for text in owner.values_list("text", flat=True).iterator()
        ):
            raise Refused(
                "quote the shop owner's correction exactly from a message you already read."
            )
        if value:
            if next(product_card.literal_fragments(quote, value), None) is None:
                raise Refused("use replacement words in the owner's quote for this line.")
        elif self.replaces is not None or not _owner_wants_card_line_cleared(self.line, quote):
            raise Refused(
                "quote where the shop owner asked to clear this line or said it was unknown."
            )


class ReadPage(Tool):
    """Start a job for an ad, from the link to the product's page. Reads the page and keeps
    its text and its product photos: everything the ad says and shows comes from them. Says
    which photos were skipped and why."""

    name = "read_page"
    stops_ad_when_filter_blocks = True

    link: str = Field(description="The link to the product's page, as the shop owner gave it.")
    target_seconds: int | None = Field(
        description="How long the shop owner wants the ad to be, in seconds, or null if they "
        "didn't say."
    )

    # Validators rather than max_length or ge, which OpenAI's strict schema doesn't accept.
    @field_validator("link")
    @classmethod
    def _a_link_to_a_page(cls, link: str) -> str:
        if len(link) > 2000:
            raise ValueError("it is over 2,000 characters, too long to be stored")
        try:
            URLValidator(schemes=["http", "https"])(link)
        except ValidationError:
            raise ValueError(f'"{link}" isn\'t a link to a web page') from None
        return link

    @field_validator("target_seconds")
    @classmethod
    def _a_length_that_can_be_stored(cls, seconds: int | None) -> int | None:
        if seconds is not None and not 1 <= seconds <= 32_767:
            raise ValueError("the length has to be from 1 to 32,767 seconds")
        return seconds

    def run(self, call: ToolCall) -> str | ToolResult:
        try:
            told = self._read(call)
        except SavedPageMissing as error:
            notices.record(
                call.session, notices.SAVED_PAGE_MISSING, str(error), Message.Level.PROBLEM
            )
            raise Failed(str(error)) from error
        job = _product_job(call)
        if job is None:
            return told
        if not _page_read(job):
            return (
                f"{told}\n{page_video_watch.WATCHING}"
                if page_video_watch.in_progress(job)
                else told
            )
        # The producer reads the page and sees its library itself (ADR 0018).
        return page_for_producer.with_the_page(job, told)

    def _read(self, call: ToolCall) -> str:
        job = _product_job(call)
        existing_ad = job is not None
        if job is None:
            job = Job.start(call.session, product_url=self.link, target_seconds=self.target_seconds)
            call.job = job
            call.save(update_fields=["job"])
        if _page_read(job):
            hard_list.refuse_another_product(job, self.link)
            # A read that stopped once the page was kept may have left photos out of the
            # job's library: they join it now.
            add_kept_photos(job)
            product_card.resume(job)
            if page_video_watch.resume(job, retry_failed=True):
                return (
                    f"{self.link} was already read for this ad. "
                    "Its video watch is being tried again in the background."
                )
            return (
                f"{self.link} was already read for this ad, so it was not read again. The ad has "
                f"{_photos(job.photos.filter(from_video=None).count())}."
            )
        if existing_ad:
            # The page before wasn't read successfully, so nothing has been made from it: the
            # ad is the same one, from this link, and has no page until this one is read.
            product = job.product
            changed_link = product.product_url != self.link
            with page_video_watch.resetting_page(job, replace_gallery=changed_link):
                discarded_card = product_card.clear(product) if changed_link else []
                product.product_url = self.link
                product.page_text = ""
                product.page_reviews = []
                product.selling_facts = {}
                product.shop_logo = ""
                product.brand_colours = []
                product.page_branding_queued_at = None
                product.page_branding_retried = False
                product.page_text_full = ""
                product.page_html_key = ""
                product.save(
                    update_fields=[
                        "product_url",
                        "page_text",
                        "page_reviews",
                        "selling_facts",
                        "shop_logo",
                        "brand_colours",
                        "page_branding_queued_at",
                        "page_branding_retried",
                        "page_text_full",
                        "page_html_key",
                        *discarded_card,
                    ]
                )
                job.target_seconds = self.target_seconds
                job.status = Job.Status.READING_PAGE
                job.save(update_fields=["target_seconds", "status"])
        try:
            with step_lines.showing(call.session, step_lines.FETCHING_PAGE):
                checked = read_and_check_page(job, self.link)
        except page.PageUnreadable as error:
            post_notice(
                job,
                notices.PAGE_UNREADABLE,
                PAGE_NOT_OPENED,
                Message.Level.PROBLEM,
                wants_pasted_page=True,
            )
            raise Failed(f"the page couldn't be read: {error} {PASTE_IN_THE_PANEL}") from error
        read, product_page, check = checked.read, checked.product_page, checked.check
        download = read.download
        if check.decision == "unreadable":
            post_notice(
                job,
                notices.PAGE_UNREADABLE,
                f"{PAGE_TEXT_UNUSABLE} {check.reason} {PASTE_OR_LINK}",
                Message.Level.PROBLEM,
                wants_pasted_page=True,
            )
            raise Failed(
                f"the page was read but can't be used: {check.reason} {PASTE_IN_THE_PANEL}"
            )
        product_card.start(job, product_page.text)
        # Before the photos: a page whose text can't be copied isn't read, and keeps nothing.
        # The photos are picked while the text is copied.
        try:
            with step_lines.showing(call.session, step_lines.COPYING_AND_PICKING):
                copied, picked = copy_and_pick(job, read, product_page)
        except (UnusableReply, OutsideServiceDown) as error:
            raise Failed(
                f"picking this product's own text out of the page failed ({error}), so the "
                "page wasn't read. Tell the shop owner they can ask to read it again."
            ) from error
        for notice, level in picked.notices:
            post_notice(job, notices.PHOTO_PICKER, notice, level)
        # The product's colour list, before any photo is labelled from it (#273 point 2).
        if picked.colours:
            job.product.colours = list(picked.colours)
            job.product.save(update_fields=["colours"])
        # The product options too, before any photo is labelled with one (#780).
        if picked.options:
            job.product.product_options = list(picked.options)
            job.product.save(update_fields=["product_options"])
        # Without Firecrawl set up nothing is picked off the page, which is a setup mistake
        # the notice already names, not a doubt about this page's photos.
        declared = picked.urls is None and read.marked is not None
        with step_lines.showing(call.session, step_lines.NOTING_PHOTOS):
            if picked.urls is None:
                skipped = save_photos(job, product_page.photo_urls)
            else:
                logo_urls = product_page.shop_logo_urls
                if logo_urls and isinstance(read.marked, firecrawl.Marked):
                    logo_urls = page_branding.with_current_sources(
                        logo_urls, photos.numbered(read.marked.marks), download.final_url
                    )
                logos = {photos.same_key(url) for url in logo_urls}
                urls = [
                    url
                    for url in picked.urls
                    if photos.same_key(url) not in logos
                    and photos.same_key(picked.as_given.get(url, url)) not in logos
                ]
                if picked.urls and not urls:
                    urls = product_page.photo_urls
                    declared = True
                skipped = save_photos(
                    job,
                    urls,
                    copies={
                        url: tuple(link for link in links if photos.same_key(link) not in logos)
                        for url, links in picked.copies.items()
                    },
                    labels=picked.labels,
                    faces=picked.faces,
                    unnoted=picked.unnoted,
                    as_given=picked.as_given,
                    seen_small=picked.seen_small,
                )
                if skipped and not job.photos.exclude(source_url="").exists():
                    post_notice(
                        job,
                        notices.PAGE_PHOTOS_NOT_KEPT,
                        _none_kept(skipped),
                        Message.Level.PROBLEM,
                    )
                    skipped = save_photos(job, product_page.photo_urls)
                    declared = True
                elif skipped:
                    post_notice(
                        job,
                        notices.PAGE_PHOTOS_NOT_KEPT,
                        _not_downloaded(skipped),
                        Message.Level.PROBLEM,
                    )
            # The job's library starts from the page's photos, labelled, before the videos' look
            # frames join it.
            add_kept_photos(job, product_text=copied.text)
        # Only once every photo is kept: a worker that stops part-way through them leaves the
        # page unread, so the read run again keeps them all rather than the few already kept.
        with transaction.atomic():
            keep_page(job, download, product_page, copied)
            page_video_watch.prepare(job, picked.videos, page_url=download.final_url)
        if messages.page_panel_wanted(call.session):
            post_notice(
                job,
                notices.PANEL_CLOSED,
                PANEL_NOT_NEEDED,
                Message.Level.INFO,
                wants_pasted_page=False,
            )
        # The pictures cut from its videos are the planner's, not news to the owner.
        kept = job.photos.filter(from_video=None).count()
        if kept == 0:
            post_notice(
                job,
                notices.NO_PRODUCT_PHOTO,
                "I couldn't find a photo of your product on the page. Attach one and I'll make "
                "the ad.",
                Message.Level.PROBLEM,
            )
        told = [f"Started job {job.pk} and read {download.final_url}. {check.reason}"]
        if download.final_url != self.link:
            told.append(f"The link led to {download.final_url}, so that is the page read.")
        told.append(f"Kept {_photos(kept)}.")
        if product_options.offered(job):
            told.append(f"The page sells these product options: {'; '.join(job.product_options)}.")
        if skipped:
            told.append(f"Skipped {len(skipped)} photo{'s' if len(skipped) != 1 else ''}:")
            told += [f"- {photo.url}: {photo.reason}" for photo in skipped]
        if kept == 0:
            told.append(
                "Every scene is made from a product photo, so ask the shop owner to attach "
                "at least one."
            )
        job.product.photo_worry = _doubtful(picked.blocked, declared, kept) if kept else ""
        job.product.save(update_fields=["photo_worry"])
        if job.photo_worry:
            told.append(f"The photos are in doubt: {job.photo_worry}")
        return "\n".join(told)


class PhotoShows(BaseModel):
    """What one of the shop owner's photos shows, from what they said about it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    photo: int = Field(
        description='The photo\'s number, as the chat gives it: "owner photo 3" is 3.'
    )
    shows: Literal["the product", "something else"] = Field(
        description='"the product" when it shows the product the ad sells; "something else" '
        "when they said it shows their presenter or something else for the ad, such as their "
        "kitchen. If their words don't say, look at the photo, take the likeliest reading, "
        "and tell them what you chose."
    )


class UsePhotos(Tool):
    """Add the product photos the shop owner attached to their messages in this chat to the
    job, after the page's own. Say what each of their photos shows: only those of the product
    are added. Use it when the page had no usable photos or they want their own used."""

    name = "use_photos"

    photos: list[PhotoShows] = Field(
        description="Every photo the shop owner attached in this chat, each once."
    )

    def run(self, call: ToolCall) -> str | ToolResult:
        job = _with_product_page(call, "the photos belong to its ad")
        if _product_has_plan(job):
            raise Refused(
                "the ad is already planned, so its product photos can't change now. A photo of "
                "the shop owner's own thing goes with a note on a scene, once its clip is made."
            )
        attached_photos = messages.owner_photos(call.session, through=call.read_up_to)
        said = {each.photo: each.shows for each in self.photos}
        unsaid = [number for number in attached_photos if number not in said]
        if len(said) != len(self.photos) or set(said) - attached_photos.keys():
            raise Refused(
                f"the chat has {_owner_photos(attached_photos)}: say what each shows, "
                "once, by its number."
            )
        if unsaid:
            raise Refused(
                "say what each of the shop owner's photos shows: you left out owner photo"
                f"{'s' if len(unsaid) > 1 else ''} {listed_numbers(unsaid)}."
            )
        others = [number for number, shows in said.items() if shows == "something else"]
        kept = set(job.photos.values_list("file", flat=True))
        added = 0
        for number, attached in attached_photos.items():
            if attached.file in kept or number in others:
                continue
            added += 1
            # The shop owner's photo was never seen by the picker, so it is noted on its own.
            keep_attached_photo(
                job,
                attached.file,
                has_face=note_face(job, attached.file, attached.file),
            )
        # Each joins the job's library at the next number, after the page's photos.
        add_kept_photos(job)
        page_video_watch.resume(job)
        count = job.photos.filter(from_video=None).count()
        told = f"Added {added} of the shop owner's photos. The job now has {_photos(count)}."
        kept_before = [number for number in others if attached_photos[number].file in kept]
        presenter_files = ProducedItem.objects.filter(
            job__session=call.session, kind=ProducedItem.Kind.PORTRAIT
        ).values_list("file", flat=True)
        saved_presenters = set(presenter_files)
        others = [
            number
            for number in others
            if number not in kept_before and attached_photos[number].file not in saved_presenters
        ]
        if kept_before:
            told += (
                f" Owner photo{'s' if len(kept_before) > 1 else ''} "
                f"{listed_numbers(kept_before)} {'were' if len(kept_before) > 1 else 'was'} "
                "already added as a product photo before, and can't be taken out now: tell "
                "the shop owner so."
            )
        if others:
            # Keep unrelated photos from being planned as the product (test C9).
            told += (
                f" Owner photo{'s' if len(others) > 1 else ''} {listed_numbers(others)} "
                f"show{'' if len(others) > 1 else 's'} something else than the product, so "
                f"{'they weren' if len(others) > 1 else 'it wasn'}'t added: tell the shop owner "
                "it can't be used yet, and to send it with a note on a scene once the first "
                "version is made."
            )
        return page_for_producer.with_the_page(job, told) if _page_read(job) else told


class SeePage(Tool):
    """Read the product page and see the current library on numbered sheets, including
    pictures added or made since the page was read. Call after a pasted page or when you
    need the library back."""

    name = "see_page"
    runs_while_paused = True
    from_library_number: int | None = Field(
        default=None,
        description="The first library number to show, inclusive, or null to start at 1.",
    )

    def run(self, call: ToolCall) -> ToolResult:
        job = _product_job(call)
        if job is None or not _page_read(job):
            raise Refused("no product page has been read yet, so there is nothing to see.")
        first = 1 if self.from_library_number is None else self.from_library_number
        if first < 1:
            raise Refused("the first library number must be at least 1.")
        return page_for_producer.with_the_page(
            job, "The product page as it stands:", from_library_number=first
        )


def _not_downloaded(skipped: list[SkippedPhoto]) -> str:
    """The notice for picked photos that couldn't be kept: how many, and which."""
    listed = "\n".join(f"- {photo.url}: {photo.reason}" for photo in skipped)
    return (
        f"{_photos(len(skipped)).capitalize()} picked off the page couldn't be kept, so the ad "
        f"is made without {'them' if len(skipped) != 1 else 'it'}; the rest were kept:\n{listed}"
    )


def _none_kept(skipped: list[SkippedPhoto]) -> str:
    """The notice for when no photo picked off the page could be kept, and the page's
    declared photos are used instead."""
    listed = "".join(f"\n- {photo.url}: {photo.reason}" for photo in skipped)
    return (
        f"None of the {_photos(len(skipped))} picked off the page could be kept. "
        f"{DECLARED_INSTEAD}{listed}"
    )


# Fewer photos than this kept off the page are doubtful: the ad has little to show.
FEWEST_SURE_PHOTOS = 2


def _doubtful(blocked: bool, declared: bool, kept: int) -> str:
    """Why the photos kept off the page are doubtful, or "" if they aren't."""
    declared_ones = (
        "the ones the page declares for search engines, which may show other products or miss "
        "this one."
    )
    if blocked:
        return f"the shop's page blocked our page reader, so the photos are {declared_ones}"
    if declared:
        return f"no photos could be picked off the page, so they are {declared_ones}"
    if kept < FEWEST_SURE_PHOTOS:
        return f"only {_photos(kept)} was found on the page."
    return ""


def _photos(count: int) -> str:
    return f"{count} product photo{'s' if count != 1 else ''}"
