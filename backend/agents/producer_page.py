"""Read the product page and keep the owner's product photos and card corrections."""

import re
from contextlib import nullcontext
from functools import partial
from typing import Literal
from urllib.parse import urlsplit

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, field_validator

from chat import messages, waiting_messages
from chat.models import Message, Session
from jobs import (
    firecrawl,
    notices,
    page,
    page_branding,
    photos,
    product_card,
    product_look,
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
    filter_and_pick,
    keep_attached_photo,
    keep_page,
    note_face,
    read_and_check_page,
    save_photos,
)

from . import (
    first_reply,
    hard_list,
    page_customer_photos,
    page_for_producer,
    page_video_watch,
)
from .loop import Failed, Refused, Tool, ToolResult
from .models import AUTOMATIC_PAGE_CALL, COMPARE_PRODUCT_PAGES, ToolCall
from .owner_duration import owner_ad_duration
from .producer_common import (
    _owner_photos,
    _page_read,
    _product_job,
    _with_product_page,
    listed_numbers,
    normalised_note,
)
from .producer_comparison import MOST_LINKS, kept_page
from .read_progress import Progress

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


_PART_LIST = "; ".join(f"{part} ({label})" for part, label in product_look.PART_NAMES.items())


class LookPartChange(BaseModel):
    part: str = Field(
        description=f"The look line part to change, by its name: one of {_PART_LIST}."
    )
    text: str = Field(
        description="The part's whole new words, in the look line's own style: what it is and "
        "what it is not, no soft or sales words. Only anything_else may be an empty string."
    )


def look_changes(look_parts: list[LookPartChange]) -> tuple[dict[str, str], list[str]]:
    """The look line parts named, each by its LookParts field with its new words, and the
    parts named twice (the last words kept). Refused: an unknown part, or blank words for a
    part other than anything_else."""
    changes: dict[str, str] = {}
    twice: list[str] = []
    for change in look_parts:
        part = product_look.part_named(change.part)
        if part is None:
            raise Refused(
                f"{change.part!r} is not a part of the look line. The parts are: {_PART_LIST}."
            )
        if not change.text.strip() and part != product_look.EMPTIABLE_PART:
            raise Refused(
                f"give new words for {part}. Only anything_else (Anything else) can be emptied."
            )
        if part in changes:
            twice.append(part)
        changes[part] = change.text
    return changes, twice


def save_look_changes(job: Job, changes: dict[str, str]) -> bool:
    """Save the changed parts of the product's look line, every other part kept; whether
    the look line had never been written (it then holds only these parts). A look line being
    written, or not started though real photos are in, is waited for first, so the write
    can't save over this change."""
    if product_look.still_to_write(job):
        product_look.ensure(job)
    product = Product.objects.get(pk=job.product_id)
    unwritten = product_look.saved_parts(product) is None
    product_look.change_parts(product, changes)
    return unwritten


class CorrectProductCard(Tool):
    """Correct one Product card line for every ad in the chat when the shop owner says it is wrong.
    Costs nothing.

    The Look line is the app's reading of the shop's real photos, written in named parts, and code
    adds it to every drawing of the product at the moment the picture is drawn. When the owner
    corrects how the product looks, use line "look" and change only the parts that are wrong:
    every part you don't name stays exactly as it is, so the parts that were right are kept. Put
    what fits no part in anything_else."""

    name = "correct_product_card"

    line: product_card.CardLine | Literal["look"] = Field(
        description="The one Product card line to correct: name, brand, real_size, behaviour, or "
        "look for the Look line."
    )
    value: str | None = Field(
        default=None,
        description="The exact replacement words from the owner's quote, including units. Use an "
        "empty string when the owner asks to clear this line or says it is unknown. A name or "
        "brand fits in 200 characters, a real size in 300. Required for every line but look.",
    )
    owner_quote: str = Field(
        default="",
        description="The exact clause in the shop owner's message that states the corrected fact "
        "for this line or asks to clear it. Not needed for the look line.",
    )
    look_parts: list[LookPartChange] = Field(
        default_factory=list,
        description="For the look line only: each part to change with its whole new words. Name "
        "only the parts that are wrong.",
    )
    replaces: str | None = Field(
        default=None,
        description="The exact old words on this line that the new words replace. Use null to "
        "replace or clear the whole line.",
    )

    def run(self, call: ToolCall) -> str:
        if self.line == "look":
            return self._correct_look(call)
        if self.value is None:
            raise Refused(f"give the corrected words for {self.line} in value.")
        value = normalised_note(self.value)
        self._check_owner_words(call, value, self.line)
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
            if self.look_parts:
                result = f"look_parts were left out: they only change the look line. {result}"
            # Settle the successful reply after a restart even if the owner has paused meanwhile.
            call.result = result
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
            return result

    def _correct_look(self, call: ToolCall) -> str:
        """Change only the named parts of the look line (Julian, Dec 10 2026: never a new
        description from the owner's sentence). No owner quote, and no check of the new words
        (Julian, Dec 9 2026); only a missing, unknown or blank part is refused. A look line
        that was never written keeps just the parts named."""
        if not self.look_parts:
            raise Refused(
                "no part was given. Name each look line part that is wrong in look_parts, with "
                "its new words."
            )
        changes, twice = look_changes(self.look_parts)
        job = call.session.jobs.first()
        if job is None:
            raise Refused("read the product page before correcting its look line.")
        unwritten = save_look_changes(job, changes)
        product = Product.objects.get(pk=job.product_id)
        result = f"Changed the look line's {', '.join(changes)}; every other part is as it was."
        if unwritten:
            result = (
                f"Changed the look line's {', '.join(changes)}. The look line had not been "
                "written, so it now holds only these parts."
            )
        result += f"\n\n{product_card.for_producer(product)}"
        if twice:
            result = f"{', '.join(twice)} was named twice, so the last words are kept. {result}"
        if self.value is not None or self.replaces is not None:
            result = f"value and replaces were left out: the look line changes by parts. {result}"
        if older := product_look.drawn_with_an_older_look(call.session):
            result += f"\n\n{product_look.older_look_line(older)}"
        call.result = result
        call.answer = "made"
        call.save(update_fields=["result", "answer"])
        return result

    def _check_owner_words(self, call: ToolCall, value: str, line: product_card.CardLine) -> None:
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
        elif self.replaces is not None or not _owner_wants_card_line_cleared(line, quote):
            raise Refused(
                "quote where the shop owner asked to clear this line or said it was unknown."
            )


_WEB_LINK = re.compile(
    r"https?://(?:(?!,https?://|\)\[[^\]\n]*\]\(https?://)[^\s<>\"'])+", re.IGNORECASE
)


def owners_length(text: str) -> int | None:
    """The ad length the owner's message asks for, its links taken out first."""
    return owner_ad_duration(_WEB_LINK.sub(" ", text))


def owner_web_links(text: str) -> list[str]:
    """Keep each web link in order, including links next to commas and Markdown links."""
    return [_unpunctuated_link(link) for link in _WEB_LINK.findall(text)]


def _unpunctuated_link(link: str) -> str:
    """Leave balanced parentheses inside URLs while stripping surrounding prose."""
    link = link.rstrip(".,;:!?")
    for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
        while link.endswith(closing) and link.count(closing) > link.count(opening):
            link = link[:-1].rstrip(".,;:!?")
    return link


def start_owner_link(session: Session) -> ToolCall | None:
    """Read or compare the owner's links straight from chat, with the session row locked."""
    products = Product.objects.filter(session=session)
    if session.paused_at is not None or products.exclude(page_html_key="", page_text="").exists():
        return None
    said = session.messages.filter(
        role=Message.Role.USER, seq__gt=session.producer_read_up_to, pasted_page=False
    )
    comparisons = session.tool_calls.filter(tool=COMPARE_PRODUCT_PAGES)
    for message in said.order_by("-seq"):
        links = owner_web_links(message.text)
        if not links:
            continue
        if len(links) > MOST_LINKS:
            return None
        try:
            links = [page.product_link(link) for link in links]
        except ValueError:
            return None
        arguments: dict[str, object]
        if len(links) == 1:
            # The Producer decides whether a follow-up link is a product choice.
            if (
                products.exclude(product_url="").exists()
                or comparisons.filter(answer="made").exists()
            ):
                return None
            tool = ReadPage.name
            arguments = {
                "link": links[0],
                "target_seconds": owners_length(message.text),
            }
            why = "I’m reading the product link the owner sent."
        else:
            if comparisons.exists() or len({page.site_of(urlsplit(link)) for link in links}) != 1:
                return None
            tool = COMPARE_PRODUCT_PAGES
            arguments = {"links": links}
            why = "I’m comparing the product links the owner sent."
        call, new = ToolCall.objects.get_or_create(
            session=session,
            call_id=f"{AUTOMATIC_PAGE_CALL}{message.seq}",
            defaults={
                "agent": "producer",
                "tool": tool,
                "arguments": arguments,
                "why": why,
                "read_up_to": message.seq,
            },
        )
        if new:
            waiting_messages.mark_taken(session, [message])
            return call
        return None
    return None


def read_pasted_link(message: Message, link: str) -> None:
    """Have the page at `link`, pasted in the page panel, read as the app reads the first link
    sent in the chat: the Producer's loop runs this read before its next turn. The first
    ad, which the read is for, keeps the length it was started with."""
    first = message.session.jobs.order_by("number").first()
    ToolCall.objects.create(
        session_id=message.session_id,
        call_id=f"{AUTOMATIC_PAGE_CALL}{message.seq}",
        agent="producer",
        tool=ReadPage.name,
        arguments={"link": link, "target_seconds": first.target_seconds if first else None},
        why="I’m reading the product link the owner sent in the page panel.",
        read_up_to=message.seq,
    )


def _usable(
    progress: Progress,
    reply: first_reply.Schedule | None,
    job: Job,
    product_page: page.ProductPage,
) -> None:
    """The page passed its check: saved for the ideas wait, then the first reply is asked."""
    progress.page_usable(product_page)
    if reply is not None:
        reply(job, product_page)


class ReadPage(Tool):
    """Start a job for an ad, from the link to the product's page. Reads the page and keeps
    its text and its product photos. Says which photos were skipped and why."""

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
        return page.product_link(link)

    @field_validator("target_seconds")
    @classmethod
    def _a_length_that_can_be_stored(cls, seconds: int | None) -> int | None:
        if seconds is not None and not 1 <= seconds <= 32_767:
            raise ValueError("the length has to be from 1 to 32,767 seconds")
        return seconds

    def run(self, call: ToolCall) -> str | ToolResult:
        automatic = call.call_id.startswith(AUTOMATIC_PAGE_CALL)
        try:
            with first_reply.before_ideas() if automatic else nullcontext(None) as reply:
                told = self._read(call, reply)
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

    def _read(self, call: ToolCall, reply: first_reply.Schedule | None) -> str:
        job = _product_job(call)
        existing_ad = job is not None
        if job is None:
            job = Job.start(call.session, product_url=self.link, target_seconds=self.target_seconds)
            call.job = job
            call.save(update_fields=["job"])
        if _page_read(job):
            hard_list.refuse_another_product(job, self.link)
            if reply is not None:
                reply(job, None)
            # A read that stopped once the page was kept may have left photos out of the
            # job's library: they join it now.
            add_kept_photos(job)
            product_card.resume(job)
            page_customer_photos.resume(job)
            if page_video_watch.resume(job, retry_failed=True):
                return (
                    f"{self.link} was already read for this ad. "
                    "Its video watch is being tried again in the background."
                )
            # A product read before the look line existed, or left pending by a restart.
            product_look.start(job)
            kept = job.product.photos.filter(from_video=None, from_customer=False).count()
            return (
                f"{self.link} was already read for this ad, so it was not read again. The ad has "
                f"{_photos(kept)}."
            )
        if existing_ad:
            # The page before wasn't read successfully, so nothing has been made from it: the
            # ad is the same one, from this link, and has no page until this one is read.
            product = job.product
            changed_link = product.product_url != self.link
            with page_video_watch.resetting_page(job, replace_gallery=changed_link):
                discarded_card = (
                    [*product_card.clear(product), *product_look.clear(product)]
                    if changed_link
                    else []
                )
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
        # What the read finds, saved as it is found, for the ideas wait (spec #1567).
        progress = Progress(call)
        try:
            with step_lines.showing(call.session, step_lines.FETCHING_PAGE):
                checked = read_and_check_page(
                    job,
                    self.link,
                    on_usable=partial(_usable, progress, reply, job),
                    compared_page=kept_page(call.session, self.link),
                    filter_early=True,
                    on_filtered=progress.filtered,
                )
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
        if isinstance(read.marked, firecrawl.Marked):
            progress.marked(read.marked.marks)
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
        with step_lines.showing(call.session, step_lines.READING_AND_PICKING):
            filtered, picked = filter_and_pick(
                job,
                read,
                product_page,
                checked.filtering,
                on_filtered=progress.filtered,
                on_picked=progress.picked,
            )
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
        declared_urls = [
            url for url in product_page.photo_urls if photos.same_key(url) not in picked.review_keys
        ]
        with step_lines.showing(call.session, step_lines.NOTING_PHOTOS):
            if picked.urls is None:
                skipped = save_photos(job, declared_urls)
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
                    and all(
                        photos.same_key(copy) not in logos for copy in picked.as_given.get(url, ())
                    )
                ]
                if picked.urls and not urls:
                    urls = declared_urls
                    declared = True
                skipped = save_photos(
                    job,
                    urls,
                    labels=picked.labels,
                    faces=picked.faces,
                    unnoted=picked.unnoted,
                    as_given=picked.as_given,
                    seen_small=picked.seen_small,
                    copy_groups=picked.copy_groups,
                )
                if (
                    skipped
                    and not job.product.photos.filter(from_customer=False)
                    .exclude(source_url="")
                    .exists()
                ):
                    post_notice(
                        job,
                        notices.PAGE_PHOTOS_NOT_KEPT,
                        _none_kept(skipped),
                        Message.Level.PROBLEM,
                    )
                    skipped = save_photos(job, declared_urls)
                    declared = True
                elif skipped:
                    post_notice(
                        job,
                        notices.PAGE_PHOTOS_NOT_KEPT,
                        _not_downloaded(skipped),
                        Message.Level.PROBLEM,
                    )
            progress.kept(
                job.product.photos.filter(from_video=None, from_customer=False)
                .exclude(source_url="")
                .count()
            )
            # The job's library starts from the page's photos, labelled, before the videos' look
            # frames join it.
            add_kept_photos(job, product_text=filtered.text, check_on_screen=False)
            progress.photos_done()
        # Only once every photo is kept: a worker that stops part-way through them leaves the
        # page unread, so the read run again keeps them all rather than the few already kept.
        with transaction.atomic():
            keep_page(job, download, product_page, filtered)
            page_video_watch.prepare(job, picked.videos, page_url=download.final_url)
            page_customer_photos.prepare(
                job, picked.customer_photo_urls, product_name=product_page.name
            )
        if messages.page_panel_wanted(call.session):
            post_notice(
                job,
                notices.PANEL_CLOSED,
                PANEL_NOT_NEEDED,
                Message.Level.INFO,
                wants_pasted_page=False,
            )
        # The pictures cut from its videos are the planner's, not news to the owner.
        kept = job.product.photos.filter(from_video=None, from_customer=False).count()
        missing = kept == 0 and not picked.videos
        if missing:
            post_notice(
                job,
                notices.NO_PRODUCT_PHOTO,
                page_for_producer.NO_PRODUCT_PHOTO_OWNER,
                Message.Level.PROBLEM,
            )
        told = [f"Started job {job.pk} and read {download.final_url}. {check.reason}"]
        if download.final_url != self.link:
            told.append(f"The link led to {download.final_url}, so that is the page read.")
        told.append(f"Kept {_photos(kept)}.")
        if product_options.offered(job):
            options = "; ".join(job.product.product_options)
            told.append(f"The page sells these product options: {options}.")
        if skipped:
            told.append(f"Skipped {len(skipped)} photo{'s' if len(skipped) != 1 else ''}:")
            told += [f"- {photo.url}: {photo.reason}" for photo in skipped]
        if missing:
            told.append(page_for_producer.NO_PRODUCT_PHOTO_FACT)
        job.product.photo_worry = _doubtful(picked.blocked, declared, kept) if kept else ""
        job.product.save(update_fields=["photo_worry"])
        if job.product.photo_worry:
            told.append(f"The photos are in doubt: {job.product.photo_worry}")
        return "\n".join(told)


class PhotoShows(BaseModel):
    """What one of the shop owner's photos shows, from what they said about it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    photo: int = Field(
        description='The photo\'s number, as the chat gives it: "owner photo 3" is 3.'
    )
    shows: Literal["the product", "something else"] = Field(
        description='"the product" when the attachment shows the product the ad sells; '
        '"something else" for any other reference, such as a person or place.'
    )


class UsePhotos(Tool):
    """Add selected owner attachments as Product photos, after the page's own photos.
    Choose the owner photos that show this product."""

    name = "use_photos"

    photos: list[PhotoShows] = Field(description="The owner photos to consider, each named once.")

    def run(self, call: ToolCall) -> str | ToolResult:
        job = _with_product_page(call, "the photos belong to its ad")
        attached_photos = messages.owner_photos(call.session, through=call.read_up_to)
        said = {each.photo: each.shows for each in self.photos}
        if len(said) != len(self.photos) or set(said) - attached_photos.keys():
            raise Refused(
                f"the chat has {_owner_photos(attached_photos)}: name the selected photos "
                "once, by number."
            )
        others = [number for number, shows in said.items() if shows == "something else"]
        kept = set(job.product.photos.filter(from_customer=False).values_list("file", flat=True))
        added = 0
        for number in sorted(said):
            attached = attached_photos[number]
            if attached.file in kept or number in others:
                continue
            added += 1
            # The shop owner's photo was never seen by the picker, so it is noted on its own.
            keep_attached_photo(
                job,
                attached.file,
                has_face=note_face(job, attached.file, attached.file),
            )
            kept.add(attached.file)
        # Each joins the job's library at the next number, after the page's photos.
        add_kept_photos(job)
        page_video_watch.resume(job)
        count = job.product.photos.filter(from_video=None, from_customer=False).count()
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
                "already saved in the Product photos."
            )
        if others:
            told += (
                f" Owner photo{'s' if len(others) > 1 else ''} {listed_numbers(others)} "
                f"show{'' if len(others) > 1 else 's'} something else than the product, so "
                f"{'they weren' if len(others) > 1 else 'it wasn'}'t added as Product photos. "
                "Use the existing owner attachments when the ad needs them."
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
        requested = 1 if self.from_library_number is None else self.from_library_number
        shown = page_for_producer.with_the_page(
            job, "The product page as it stands:", from_library_number=max(1, requested)
        )
        if requested < 1:
            return ToolResult(
                f"{shown.text}\nCode changed: the library starts at 1.", shown.pictures
            )
        return shown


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
