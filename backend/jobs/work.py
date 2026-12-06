"""The work the producer's tools do on a job: reading its page, planning it, making its
person, running the planning checks, making the music, making each scene and assembling the
finished ad."""

import contextvars
import hashlib
import io
import json
import logging
import math
import mimetypes
import re
import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from copy import copy
from dataclasses import asdict, dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID, uuid4

import PIL.Image
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Max, Q, QuerySet
from django.utils import timezone

from adforge import file_store
from adforge.retry import OutsideServiceDown, with_retries
from chat import messages, waiting_messages
from chat.messages import ChatMessage
from chat.models import Attachment, Message
from gateway import catalog, service_limits
from gateway.gateway import (
    IMAGE_TYPE_NAMES,
    UnreadableImage,
    call_model,
    collect_clip,
    draw_picture,
    edit_picture,
    make_music,
    past_the_safety_filter,
    refused_by_filter,
    refused_by_halving,
    submit_broll_clip,
    transcribe,
    transcription_from,
    transcription_output,
)
from gateway.models import ModelCall
from gateway.types import (
    BlockedBySafetyFilter,
    BrollClipHandoff,
    ClipFailed,
    Handoff,
    Image,
    Judgement,
    ModelRequestFailed,
    MusicHandoff,
    NotSetUp,
    ReferenceVideo,
    RefusedForMoney,
    UnusableReply,
)
from jobs.ad_photos import photos_for_ad
from jobs.music_mix import DEFAULT_MUSIC_MIX, MusicMix
from jobs.notices import warnings_for_ad
from jobs.presenter_words import presenter_words

from . import (
    ad_words,
    assembly,
    auto_fix,
    clip_judge,
    cut_out,
    firecrawl,
    key_moment,
    library,
    library_items,
    library_sheets,
    notices,
    on_screen_check,
    owner_parts,
    page,
    page_source,
    page_text,
    photo_quality,
    photos,
    picker_grids,
    product_card,
    product_options,
    reference_photos,
    side_photos,
    step_lines,
)
from .beats import music_beats, music_join, on_the_beat
from .card_parts import PICTURES, CardParts, PartKind, sale_end_words
from .checks import (
    FACT_CHECK_INSTRUCTIONS,
    LENGTH_ALLOWANCE_SECONDS,
    PLAN_FORM_FACT_RULES,
    SHORTEN_LINE_INSTRUCTIONS,
    FactCheck,
    FactCheckHandoff,
    LineToCheck,
    RewrittenLine,
    ShortenLineHandoff,
    count_words,
    fact_check_for,
    line_seconds,
)
from .job_locks import one_job_at_a_time as _one_job_at_a_time
from .library import Drawn, PictureLabel, SentList, lock_picture_positions, watch_of
from .models import (
    BROLL_FIELDS,
    CLIP_ONLY_INPUTS,
    HISTORICAL_SCENE_WORK,
    STEP_BROLL_FIELDS,
    AgentFix,
    AgentFixTry,
    Job,
    OwnerQuestion,
    PhotoInAd,
    ProducedItem,
    ProductPhoto,
    ProductVideo,
    ReferenceAdBreakdown,
    ReferencePhoto,
    Scene,
    SceneStep,
)
from .music_audio import MusicTiming
from .music_ending import MusicJoin, NoEnding, Placement
from .notices import post_left_out_by_the_filter, post_notice, post_refused_by_the_filter
from .owner_direction import (
    keeps_exact_line,
    remember_line,
    tell_line_change,
    words_to_keep,
)
from .pace import (
    END_CARD_SECONDS,
    FIXED_WORDS_PER_SECOND,
    LONGEST_BROLL_LINE_SECONDS,
    LONGEST_CLIP_SECONDS,
    ad_seconds,
    h3_clip_seconds,
    h3_line_problem,
    most_words_in_a_broll_line,
    short_line_finding,
    target_length_finding,
)
from .picture_check import (
    ASKS,
    FAILS_TO_FAIL,
    STARTING_PICTURE_CHECK,
    StartingPictureVerdict,
)
from .plan_form import CastMember
from .reference_photos import ReferencePhotoUnusable
from .scene_details import Need
from .scene_look import with_ad_look
from .scene_paths import is_silent, legacy_silent_plan, silent_scene_seconds
from .scenes import (
    AD_ROOM_WORDS,
    BEFORE_PICTURE_INSTRUCTIONS,
    CHANGED_PLACE_WORDS,
    PERSON_IN_ROOM_PROMPT,
    ROOM_ALONE_PROMPT,
    ROOM_FROM_PERSON_PROMPT,
    SCENE_NEW_PLACE_PROMPT,
    SCENE_PLACE_EDIT_PROMPT,
    BeforePictureHandoff,
    BeforePicturePlan,
    BrollSceneToDraw,
)
from .threads import closing_its_connection as _closing_its_connection
from .threads import page_photo_answers

if TYPE_CHECKING:
    from agents.models import ToolCall

CHECK_INSTRUCTIONS = """\
You check whether a product page was read properly. It may have been read in a real \
browser, or with a plain HTTP request, in which case nothing that needs JavaScript ran. You \
get the page's visible text, followed by any product data the page declares for search \
engines.
Decide "readable" if the text names one product and says what it is, enough to script a \
short video ad from. Decide "unreadable" if the text is mostly empty, a loading screen, a \
cookie wall, a bot check or an error page, or if it lists many products (a category, \
collection or search page) instead of showing one. The link may have redirected: page_url \
is the page actually read. The text may instead have been pasted by the shop owner from the \
page, when it couldn't be read from the link: judge it the same way.
Give one sentence saying why, written for the shop owner."""

logger = logging.getLogger(__name__)


class PageCheckHandoff(Handoff):
    product_url: str
    page_url: str
    page_text: str
    photo_count: int  # Product photos the page declares; they're downloaded after the check.


class PageCheck(Judgement):
    decision: Literal["readable", "unreadable"]


NO_FIRECRAWL = (
    "Firecrawl isn't set up (FIRECRAWL_API_KEY is empty), so the page was read with a plain "
    "download instead: text that needs JavaScript or sits in closed tabs may be missing from "
    "the ad. This is probably a setup mistake."
)


@dataclass(frozen=True)
class PageRead:
    """What reading a page gave: the page itself, Firecrawl's marked screenshot of it and
    its record of the product. Without Firecrawl's key the other two are None; a call that
    failed gives why."""

    download: page.Download
    marked: firecrawl.Marked | firecrawl.FirecrawlFailed | None = None
    # The shop's record of the product; None if Firecrawl found none, or wasn't asked.
    record: dict[str, Any] | firecrawl.FirecrawlFailed | None = None


@dataclass(frozen=True)
class CheckedRead:
    """A page read, as parsed, and the check of whether it can be used."""

    read: PageRead
    product_page: page.ProductPage
    check: PageCheck


@dataclass(frozen=True)
class _CheckedDownload:
    download: page.Download
    product_page: page.ProductPage
    check: PageCheck
    first_problem: str | None = None
    fresh_answer: _Answer | None = None


def read_and_check_page(
    job: Job,
    link: str,
    *,
    on_usable: Callable[[page.ProductPage], None] | None = None,
    compared_page: str | None = None,
) -> CheckedRead:
    """Read and check a product page. Check a saved comparison answer while the other calls run.

    The screenshot and shop record are saved as they finish, even if the page cannot be used.
    When Firecrawl is configured, a page that failed its check is read fresh and checked again.
    """
    with_retries(lambda: page.check_where_it_points(link))
    if not settings.FIRECRAWL_API_KEY and page_source.current_source() is None:
        post_notice(job, notices.NO_FIRECRAWL, NO_FIRECRAWL, Message.Level.PROBLEM)
        download = _plain_download(link)
        product_page = page.parse(download)
        check = check_page(job, download, product_page)
        if check.decision == "readable" and on_usable is not None:
            on_usable(product_page)
        return CheckedRead(PageRead(download), product_page, check)

    if on_usable is None and compared_page is None:
        answers = _firecrawl_answers(job, link)
        checked = _check_firecrawl_page(job, link, answers["page"])
    else:
        with ThreadPoolExecutor(max_workers=1) as checks:
            started: Future[_CheckedDownload] | None = None

            def page_ready(answer: _Answer | Exception) -> None:
                nonlocal started
                started = checks.submit(
                    contextvars.copy_context().run,
                    _closing_its_connection,
                    _check_page_while_others_arrive,
                    job.pk,
                    link,
                    answer,
                    on_usable,
                )

            answers = _firecrawl_answers(
                job, link, page_ready=page_ready, compared_page=compared_page
            )
            assert started is not None
            checked = started.result()
    _keep_checked_download(job, link, checked)
    marked, record = answers["marked"], answers["product"]
    read = PageRead(
        checked.download,
        marked=_failed(marked) if isinstance(marked, Exception) else _as_marked(job, marked),
        record=_failed(record) if isinstance(record, Exception) else firecrawl.record_in(record),
    )
    return CheckedRead(read, checked.product_page, checked.check)


def _check_page_while_others_arrive(
    job_id: UUID,
    link: str,
    answer: _Answer | Exception,
    on_usable: Callable[[page.ProductPage], None] | None,
) -> _CheckedDownload:
    # The collector alone writes the saved Firecrawl responses. This thread has its own
    # Job and only returns what should be done with the full-page response after the check.
    job = Job.with_dropped.select_related("product", "session").get(pk=job_id)
    checked = _check_firecrawl_page(job, link, answer)
    if checked.check.decision == "readable" and on_usable is not None:
        on_usable(checked.product_page)
    return checked


def _check_firecrawl_page(job: Job, link: str, answer: _Answer | Exception) -> _CheckedDownload:
    if isinstance(answer, page.PageUnreadable):
        raise answer
    if isinstance(answer, Exception):
        post_notice(
            job,
            notices.FIRECRAWL_FAILED,
            f"Firecrawl couldn't open the page ({answer}). Read it with the plain download "
            "instead, so text that needs JavaScript or sits in closed tabs may be missing from "
            "the ad.",
            Message.Level.PROBLEM,
        )
        download = _plain_download(link)
    else:
        download = firecrawl.as_download(answer, link)
    product_page = page.parse(download)
    check = check_page(job, download, product_page)
    if check.decision == "readable":
        return _CheckedDownload(download, product_page, check)

    unusable = _CheckedDownload(download, product_page, check, first_problem=check.reason)
    try:
        source = page_source.current_source()
        with service_limits.for_job(job):
            fresh_answer = (source.read_page if source else firecrawl.read_page)(link, fresh=True)
    except (firecrawl.FirecrawlFailed, OutsideServiceDown, page.PageUnreadable) as error:
        logger.warning("Job %s: reading %s again, fresh, failed: %s", job.pk, link, error)
        return unusable
    fresh = firecrawl.as_download(fresh_answer, link)
    fresh_page = page.parse(fresh)
    fresh_check = check_page(job, fresh, fresh_page)
    if fresh_check.decision == "unreadable":
        return unusable
    return _CheckedDownload(fresh, fresh_page, fresh_check, check.reason, fresh_answer)


def _keep_checked_download(job: Job, link: str, checked: _CheckedDownload) -> None:
    if checked.first_problem is None:
        return
    # Keep a fresh read that passed; an unusable response is tried afresh on the next read.
    files = job.product.firecrawl.setdefault("files", {})
    if checked.fresh_answer is None:
        if files.pop("page", None) is not None:
            job.product.firecrawl.pop("picker_images", None)
            job.product.save(update_fields=["firecrawl"])
        return
    files["page"] = file_store.save(
        f"jobs/{job.pk}/firecrawl/page.json",
        json.dumps(checked.fresh_answer, ensure_ascii=False).encode(),
    )
    job.product.firecrawl.pop("picker_images", None)
    job.product.save(update_fields=["firecrawl"])
    post_notice(
        job,
        notices.PAGE_READ_AGAIN,
        f"The page's first read couldn't be used ({checked.first_problem}), so it was read again, "
        "fresh, and the second read worked.",
        Message.Level.INFO,
    )


def _failed(error: Exception) -> firecrawl.FirecrawlFailed:
    return (
        error
        if isinstance(error, firecrawl.FirecrawlFailed)
        else firecrawl.FirecrawlFailed(str(error))
    )


def page_addresses(link: str) -> list[str]:
    """Where the page at `link` is: the address it answers from, after any redirects, and
    the one it names as its own, if any. Read with a plain download, the page read's own,
    which nothing is paid for and nothing is kept from. Raises PageUnreadable for a page that
    won't open, and OutsideServiceDown if the shop stays down."""
    with_retries(lambda: page.check_where_it_points(link))
    download = _plain_download(link)
    return [address for address in (download.final_url, page.parse(download).canonical) if address]


def _plain_download(link: str) -> page.Download:
    return page.download(link, max_bytes=page.MAX_PAGE_BYTES, what="product page")


type _Answer = dict[str, Any]
type _FirecrawlCall = Literal["page", "marked", "product"]


def _firecrawl_answer(job: Job, ask: Callable[[], Any]) -> Any:
    try:
        with service_limits.for_job(job):
            return ask()
    finally:
        # These pool threads now use Postgres to take their shared service slots.
        connection.close()


def _firecrawl_answers(
    job: Job,
    link: str,
    *,
    page_ready: Callable[[_Answer | Exception], None] | None = None,
    compared_page: str | None = None,
) -> dict[_FirecrawlCall, _Answer | Exception]:
    """Firecrawl's three answers for `link`: the ones this job saved for it, if it read the
    link before, so a read run again is given the same page and pays for nothing twice; else
    new ones, asked for at the same time and each saved as soon as it arrives. A call that
    failed gives its error, which isn't saved: a read run again asks again."""
    saved: dict[str, str] = (
        job.product.firecrawl.get("files", {}) if job.product.firecrawl.get("url") == link else {}
    )
    if job.product.firecrawl.get("url") != link:
        job.product.firecrawl = {"url": link, "files": saved}
    if (
        compared_page is not None
        and "page" not in saved
        and job.product.firecrawl.get("compared_page") != compared_page
    ):
        # A failed check can discard the saved page. Remember which comparison answer was
        # used so the next read asks Firecrawl for a new page instead of seeding it again.
        job.product.firecrawl["compared_page"] = compared_page
        saved["page"] = compared_page
        job.product.save(update_fields=["firecrawl"])
    answers: dict[_FirecrawlCall, _Answer | Exception] = {
        call: json.loads(file_store.read(saved[call]))
        for call in ("page", "marked", "product")
        if call in saved
    }
    source = page_source.current_source() or firecrawl
    asks: dict[_FirecrawlCall, Callable[[], Any]] = {
        "page": lambda: source.read_page(link),
        "marked": lambda: source.marked_screenshot(link),
        "product": lambda: source.product_record(link),
    }
    # The calls only wait on Firecrawl; the answers are saved here, by this thread.
    unexpected = None
    with ThreadPoolExecutor(max_workers=3) as pool:
        asked = {
            pool.submit(contextvars.copy_context().run, _firecrawl_answer, job, ask): call
            for call, ask in asks.items()
            if call not in answers
        }
        if page_ready is not None and "page" in answers:
            page_ready(answers["page"])
        for done in as_completed(asked):
            call = asked[done]
            try:
                answer = done.result()
            except Exception as error:
                if isinstance(
                    error, (firecrawl.FirecrawlFailed, OutsideServiceDown, page.PageUnreadable)
                ):
                    answers[call] = error
                    if call == "page" and page_ready is not None:
                        page_ready(error)
                elif unexpected is None:
                    # Keep other completed work before propagating programming errors.
                    unexpected = error
                continue
            if call == "marked":
                answer, shot = answer
                saved["screenshot"] = file_store.save(
                    f"jobs/{job.pk}/firecrawl/screenshot.png", shot
                )
            answers[call] = answer
            # The picker's pictures were made from the answers before this one.
            job.product.firecrawl.pop("picker_images", None)
            saved[call] = file_store.save(
                f"jobs/{job.pk}/firecrawl/{call}.json",
                json.dumps(answer, ensure_ascii=False).encode(),
            )
            job.product.save(update_fields=["firecrawl"])
            if call == "page" and page_ready is not None:
                page_ready(answer)
    if unexpected is not None:
        raise unexpected
    return answers


def _as_marked(job: Job, answer: _Answer) -> firecrawl.Marked | firecrawl.FirecrawlFailed:
    try:
        marks = firecrawl.marks_in(answer)
    except firecrawl.FirecrawlFailed as error:
        return error
    return firecrawl.Marked(
        # Every picture's size known before the picker's list is made.
        marks=picker_grids.measured(marks),
        title=str(answer.get("metadata", {}).get("title") or ""),
        screenshot=file_store.read(job.product.firecrawl["files"]["screenshot"]),
    )


def filter_page_text(
    job: Job,
    download: page.Download,
    product_page: page.ProductPage,
    record: dict[str, Any] | firecrawl.FirecrawlFailed | None,
) -> page_text.FilteredPage:
    """Keep the page text and reviews, and record any fallback or review limit."""
    result = page_text.filter_page(
        download, product_page, job=job, record=record if isinstance(record, dict) else None
    )
    if result.fallback:
        post_notice(job, notices.PAGE_TEXT_FILTER_FAILED, result.fallback, Message.Level.PROBLEM)
    if result.review_limit_notice:
        post_notice(
            job, notices.PAGE_REVIEWS_CAPPED, result.review_limit_notice, Message.Level.INFO
        )
    return result


@dataclass(frozen=True)
class Picked:
    """The picker's photo links, gallery first, or None when the page's declared photos are
    used instead; and the notices to post about how they were picked."""

    urls: list[str] | None
    notices: list[tuple[str, Message.Level]]
    # The picked links the picker marked with a stranger's face.
    faces: frozenset[str] = frozenset()
    # Whether the picker saw a block or error page instead of the shop's product page.
    blocked: bool = False
    # The picked links the picker didn't note for a face: the record's official photos.
    unnoted: frozenset[str] = frozenset()
    # The video players the picker picked from the product's gallery, as the page script
    # found them.
    videos: tuple[dict[str, Any], ...] = ()
    # Each picked link that was sized up, with the link as the page gave it: fetched instead
    # when the biggest size can't be, as when a size-like word was the shop's own name.
    as_given: dict[str, str] = field(default_factory=dict)
    # The picker's fixed fields for each picked link it labelled.
    labels: dict[str, PictureLabel] = field(default_factory=dict)
    # Each picked link's copy group: every picked link the picker gave the same copy group,
    # in pick order. A link it gave no label is a group of its own.
    copies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # The product's colour list, as the picker wrote it (#273 point 2).
    colours: tuple[str, ...] = ()
    # The product options the page sells, as the picker named them (#780).
    options: tuple[str, ...] = ()
    # The picked links the picker saw only small or not at all (photos.seen_small): each is
    # labelled again from its own file, and its copies found by comparing files.
    seen_small: frozenset[str] = frozenset()


DECLARED_INSTEAD = (
    "Used the photos the page declares for search engines instead, which may include other "
    "products' photos and miss some of this one's."
)


PAGE_BLOCKED = (
    "The shop's page blocked our page reader: it showed a block or error page instead of the "
    f"product, so no photos could be picked off it. {DECLARED_INSTEAD}"
)


def filter_and_pick(
    job: Job, read: PageRead, product_page: page.ProductPage
) -> tuple[page_text.FilteredPage, Picked]:
    """Filter the page's text and pick its photos at the same time."""
    context = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=1) as pool:
        picking = pool.submit(context.run, _closing_its_connection, pick_photos, job, read)
        text = filter_page_text(job, read.download, product_page, read.record)
    return text, picking.result()


def pick_photos(job: Job, read: PageRead) -> Picked:
    """Keep selling photos from Firecrawl's marked screenshot and any missing gallery shots
    from the shop record. Without a marked screenshot, or when the picker fails or picks
    nothing, the page's declared photos are used. Return the fallback notices with the pick."""
    if read.marked is None:  # Firecrawl isn't set up, which was already said.
        return Picked(None, [])
    if isinstance(read.marked, firecrawl.FirecrawlFailed):
        return Picked(
            None,
            [
                (
                    f"Firecrawl couldn't take the page's marked screenshot ({read.marked}), so "
                    f"this product's photos couldn't be picked off it. {DECLARED_INSTEAD}",
                    Message.Level.PROBLEM,
                )
            ],
        )
    told: list[tuple[str, Message.Level]] = []
    record = read.record
    if isinstance(record, firecrawl.FirecrawlFailed):
        told.append(
            (
                f"Firecrawl couldn't get the shop's record of the product ({record}), so the "
                "picker had no official gallery photos to add.",
                Message.Level.PROBLEM,
            )
        )
        record = None
    elif record is None:
        told.append(
            (
                "Firecrawl found no record of the product on the page, as on many pages, so "
                "the picker had no official gallery photos to add.",
                Message.Level.INFO,
            )
        )
    marked = read.marked
    images, shown = _picker_images(job, record, marked.marks, marked.screenshot)

    def pick(images: list[Image], shown: photos.ShownLines) -> photos.PickedPhotos:
        return call_model(
            job=job,
            purpose="pick_photos",
            instructions=photos.PICK_INSTRUCTIONS,
            handoff=photos.handoff(marked.marks, marked.title, shown),
            output=photos.PickedPhotos,
            images=images,
            # A page read again, as after a worker stopped, isn't picked and paid for twice.
            pay_once=True,
        )

    try:
        picked, left_out = _picked_past_the_safety_filter(job, pick, images, shown)
    except (UnusableReply, OutsideServiceDown, BlockedBySafetyFilter) as error:
        told.append(
            (
                f"Picking this product's photos off the page failed ({error}). {DECLARED_INSTEAD}",
                Message.Level.PROBLEM,
            )
        )
        return Picked(None, told)
    if left_out:
        told.append((_left_out_by_the_filter(left_out), Message.Level.PROBLEM))
    if picked.page_blocked:
        told.append((PAGE_BLOCKED, Message.Level.PROBLEM))
        return Picked(None, told, blocked=True)
    links = photos.picked_links(
        picked, read.marked.marks, photos.record_photo_urls(record) if record else []
    )
    videos = tuple(_picked_videos(picked, read.marked.marks))
    if not links:
        told.append(
            (
                f"The photo picker found no photo of this product on the page. {DECLARED_INSTEAD}",
                Message.Level.PROBLEM,
            )
        )
        return Picked(None, told, videos=videos)
    labels, copies, unlabelled = _labels_and_copies(picked, links)
    if unlabelled:
        told.append((_kept_unlabelled(unlabelled), Message.Level.PROBLEM))
    shown_tiles = {tile for image in images for tile in picker_grids.tiles_of(image.label)} - set(
        left_out
    )
    seen_big = {
        link.url
        for link in links
        if not photos.seen_small(link.mark, read.marked.marks, shown_tiles)
    }
    return Picked(
        [link.url for link in links],
        told,
        frozenset(link.url for link in links if link.has_face),
        unnoted=frozenset(link.url for link in links if link.has_face is None),
        videos=videos,
        as_given={link.url: link.as_given for link in links if link.as_given != link.url},
        labels=labels,
        copies=copies,
        colours=tuple(picked.colours),
        options=tuple(picked.options),
        seen_small=frozenset(link.url for link in links if link.url not in seen_big),
    )


def _labels_and_copies(
    picked: photos.PickedPhotos, links: list[photos.PickedLink]
) -> tuple[dict[str, PictureLabel], dict[str, tuple[str, ...]], list[str]]:
    """Each picked link's label from the picker, from the last of its marks with fields
    that keep the library's rules; each link's copy group, by that mark's; and the first
    mark of each link left with no such fields."""
    by_mark = {picture.picture: picture for picture in picked.pictures}
    labels: dict[str, PictureLabel] = {}
    group_of: dict[str, int] = {}
    for link in links:
        found = by_mark.get(link.mark)
        if found is None:
            continue
        try:
            labels[link.url] = found.label_of(picked.colours, picked.options)
        except ValueError:
            continue
        group_of[link.url] = found.copy_group
    groups: dict[int, list[str]] = {}
    for url, group in group_of.items():
        groups.setdefault(group, []).append(url)
    copies = {
        link.url: tuple(groups[group_of[link.url]]) if link.url in group_of else (link.url,)
        for link in links
    }
    unlabelled: dict[str, str] = {}
    for link in links:
        if link.url not in labels:
            unlabelled.setdefault(link.url, link.mark)
    return labels, copies, list(unlabelled.values())


def _kept_unlabelled(marks: list[str]) -> str:
    """The notice naming the picked pictures kept without the picker's fields (the labelling
    call labels them for the library, which its own notice says)."""
    listed = f"{', '.join(marks[:-1])} and {marks[-1]}" if len(marks) > 1 else marks[0]
    return (
        f"The photo picker kept picture{'s' if len(marks) > 1 else ''} {listed} off the page "
        "without usable fields saying what each shows (its kind, side, colour and label), so "
        f"{'they' if len(marks) > 1 else 'it'} may each be kept twice if the page has another "
        "copy."
    )


def _picked_past_the_safety_filter(
    job: Job,
    pick: Callable[[list[Image], photos.ShownLines], photos.PickedPhotos],
    images: list[Image],
    shown: photos.ShownLines,
) -> tuple[photos.PickedPhotos, list[str]]:
    """The picker's answer, and the tiles of the grids left out to get it: the grids beside
    the screenshot may be left out past the safety filter, never the screenshot itself, and
    the picker isn't told of a grid's pictures it isn't shown. The tiles of the grids left out
    are then halved to find the ones the filter refuses (requirement 22), and the picker asked
    once more, shown the rest of them drawn again in grids, else the answer a probe got
    shown the most of them; when none can be had, the answer without the grids stands.
    Raises BlockedBySafetyFilter when it refuses even the screenshot."""

    def tiles(grids: list[Image]) -> list[str]:
        return [tile for grid in grids for tile in picker_grids.tiles_of(grid.label)]

    def asked(kept: list[Image]) -> photos.PickedPhotos:
        return pick(
            kept,
            picker_grids.without_tiles(shown, [t for t in tiles(images) if t not in tiles(kept)]),
        )

    picked, left = past_the_safety_filter(
        asked, images, may_leave_out=lambda image: not SCREENSHOT_PART.match(image.label)
    )
    if not left:
        return picked, []
    try:
        return _past_refused_tiles(job, asked, images, left)
    except (BlockedBySafetyFilter, UnusableReply, OutsideServiceDown, OSError) as error:
        # No probe got through, or a probe failed otherwise: the pick made without the
        # grids stands.
        logger.warning(
            "The picker's refused pictures weren't found, so their grids are out: %s", error
        )
        return picked, tiles(left)


def _past_refused_tiles(
    job: Job,
    asked: Callable[[list[Image]], photos.PickedPhotos],
    images: list[Image],
    left: list[Image],
) -> tuple[photos.PickedPhotos, list[str]]:
    """The picker's answer shown `images` but the tiles of the grids `left` the safety filter
    refuses, and those tiles, for a picker refused when shown `images`: asked once more as
    it was, as the filter may refuse a call once and pass it the next time; then the tiles
    are found by halving (requirement 22) and the picker asked once on the rest, drawn again
    in grids. When the filter refuses that too, the answer a probe got while shown the most
    tiles stands. Raises when no answer can be had."""
    try:
        return asked(images), []
    except BlockedBySafetyFilter:
        pass
    kept = [image for image in images if image not in left]
    cut = [
        tile
        for grid in left
        for tile in picker_grids.tiles_cut_from(grid.label, file_store.read(grid.key))
    ]

    # Every answer that got through while halving, with the tiles it was shown.
    passed: list[tuple[list[picker_grids.CutTile], photos.PickedPhotos]] = []

    def asked_with(some: list[picker_grids.CutTile]) -> photos.PickedPhotos:
        answer = asked(_with_grids_drawn_again(job, kept, some))
        passed.append((some, answer))
        return answer

    refused = refused_by_halving(lambda some: refused_by_filter(asked_with, some), cut)
    try:
        return asked_with([tile for tile in cut if tile not in refused]), [
            tile.label for tile in refused
        ]
    except BlockedBySafetyFilter:
        # Pictures the filter refuses only together (Wet Brush's back photo, Nov 10): the
        # answer that got through shown the most of them stands, not the one shown none.
        if not passed:
            raise
        shown, answer = max(passed, key=lambda each: len(each[0]))
        logger.warning(
            "The picker's last ask was refused, so the answer shown %d of %d tiles stands",
            len(shown),
            len(cut),
        )
        return answer, [tile.label for tile in cut if tile not in shown]


def _with_grids_drawn_again(
    job: Job, kept: list[Image], tiles: list[picker_grids.CutTile]
) -> list[Image]:
    """`kept` and `tiles` of the grids left out drawn again into grids of their kinds, each
    kind's grids in the place the picker is shown that kind. Each grid is kept in the file
    store under a name made from its picture, so the same grid drawn again is kept once."""
    drawn: list[Image] = []
    for kind, (across, side) in picker_grids.GRID_SHAPES.items():
        of_kind = [(tile.label, tile.picture) for tile in tiles if tile.kind == kind]
        for label, content in picker_grids.grids(kind, of_kind, across, side):
            named = hashlib.sha256(content).hexdigest()[:24]
            key = file_store.save_once(
                f"jobs/{job.pk}/firecrawl/grid-{named}.jpg",
                partial(bytes, content),
                whole=file_store.whole_picture,
            )
            drawn.append(Image(label, key))
    order = [*picker_grids.GRID_SHAPES]

    def place(image: Image) -> int:
        kind = picker_grids.kind_of(image.label)
        return order.index(kind) + 1 if kind in order else 0

    return sorted([*kept, *drawn], key=place)


def _left_out_by_the_filter(tiles: list[str]) -> str:
    """The notice saying which pictures beside the screenshot the picker went without."""
    kinds = {"R": "official photos", "I": "hidden pictures", "V": "video players"}
    named = []
    for letter, kind in kinds.items():
        numbers = [tile.split()[0] for tile in tiles if tile.startswith(letter)]
        if numbers:
            listed = (
                f"{', '.join(numbers[:-1])} and {numbers[-1]}" if len(numbers) > 1 else numbers[0]
            )
            named.append(f"{kind} {listed}")
    return (
        "The AI model's safety filter refused to look at some of the pictures beside the "
        f"page's screenshot ({'; '.join(named)}), so this product's photos were picked "
        "without them."
    )


def _picked_videos(picked: photos.PickedPhotos, marks: dict[str, Any]) -> list[dict[str, Any]]:
    """The video players the picker picked, as the page script found them. Numbers of
    players it wasn't shown are dropped."""
    players = {player["n"]: player for player in picker_grids.videos(marks)}
    return [players[number] for number in picked.gallery_videos if number in players]


# How each part of the screenshot is labelled for the picker, and how one is known.
SCREENSHOT_PART_LABEL = "Part {} of {} (from {} px down the page):"
SCREENSHOT_PART = re.compile(r"Part \d+ of \d+ \(from \d+ px down the page\):$")
# The most pictures the picker's model takes in one call.
MOST_PICKER_IMAGES = 50


def _picker_images(
    job: Job, record: dict[str, Any] | None, marks: dict[str, Any], screenshot: bytes
) -> tuple[list[Image], photos.ShownLines]:
    """The pictures the picker is shown, and the lines naming those beside the screenshot:
    the screenshot's parts, top to bottom, then the grids of the record's official photos,
    the hidden pictures and the video players. Kept with the job's Firecrawl answers, so a
    read run again shows the same files and pays for nothing twice."""
    kept = job.product.firecrawl.get("picker_images")
    lines = job.product.firecrawl.get("picker_lines")
    if kept is not None and lines is not None:
        return [Image(label, key) for label, key in kept], photos.ShownLines(**lines)
    images: list[Image] = []
    parts = photos.parts(screenshot)
    for number, (top, part) in enumerate(parts, 1):
        key = file_store.save(f"jobs/{job.pk}/firecrawl/part-{number}.jpg", part)
        images.append(Image(SCREENSHOT_PART_LABEL.format(number, len(parts), top), key))
    shown = picker_grids.beside_the_screenshot(record, marks)
    for number, (label, grid) in enumerate(shown.grids, 1):
        key = file_store.save(f"jobs/{job.pk}/firecrawl/grid-{number}.jpg", grid)
        images.append(Image(label, key))
    if len(images) > MOST_PICKER_IMAGES:
        raise ValueError(
            f"The picker can be shown {MOST_PICKER_IMAGES} pictures, not {len(images)}"
        )
    job.product.firecrawl["picker_images"] = [[image.label, image.key] for image in images]
    job.product.firecrawl["picker_lines"] = shown.lines.model_dump()
    job.product.save(update_fields=["firecrawl"])
    return images, shown.lines


def keep_page(
    job: Job,
    download: page.Download,
    product_page: page.ProductPage,
    filtered: page_text.FilteredPage,
    *,
    pasted: bool = False,
) -> None:
    """Store the accepted page and schedule its Product card and shop branding."""
    from .tasks import queue_page_branding

    product = job.product
    product.page_text = filtered.text
    product.page_reviews = filtered.reviews
    product.selling_facts = filtered.selling_facts
    product.page_text_full = product_page.text
    product.page_html_key = file_store.save(f"jobs/{job.pk}/page.html", download.content)
    # Where the page is, so another link to the same product is known as this ad's.
    product.page_final_url = download.final_url[:2000]
    product.page_canonical_url = product_page.canonical[:2000]
    product.shop_logo = ""
    product.brand_colours = []
    product.page_branding_queued_at = timezone.now()
    product.page_branding_retried = False
    with transaction.atomic():
        card_fields = product_card.pending_fields(product, pasted=pasted)
        product.save(
            update_fields=[
                "page_text",
                "page_reviews",
                "selling_facts",
                "page_text_full",
                "page_html_key",
                "page_final_url",
                "page_canonical_url",
                "shop_logo",
                "brand_colours",
                "page_branding_queued_at",
                "page_branding_retried",
                *card_fields,
            ]
        )
        job.status = Job.Status.PAGE_READ
        job.save(update_fields=["status"])
        if card_fields:
            transaction.on_commit(lambda: product_card.resume(job))
        queue_page_branding(job, product.page_html_key, download.charset)


def check_page(job: Job, download: page.Download, product_page: page.ProductPage) -> PageCheck:
    """Have a model judge whether the page shows one product, enough to make an ad from."""
    return call_model(
        job=job,
        purpose="check_page",
        instructions=CHECK_INSTRUCTIONS,
        handoff=PageCheckHandoff(
            product_url=job.product.product_url,
            page_url=download.final_url,
            page_text=page.for_model(product_page.text),
            photo_count=len(product_page.photo_urls),
        ),
        output=PageCheck,
        # A page read again, as after a worker stopped, isn't checked and paid for twice.
        pay_once=True,
    )


@dataclass(frozen=True)
class SkippedPhoto:
    """A photo on the page that wasn't kept, and one sentence saying why."""

    url: str
    reason: str


def save_photos(
    job: Job,
    urls: list[str],
    *,
    copies: Mapping[str, Sequence[str]] | None = None,
    labels: Mapping[str, PictureLabel] | None = None,
    faces: frozenset[str] | None = None,
    unnoted: frozenset[str] = frozenset(),
    as_given: dict[str, str] | None = None,
    seen_small: frozenset[str] = frozenset(),
) -> list[SkippedPhoto]:
    """Download and keep each photo, after any the job already has, up to MAX_PHOTOS, with
    the picker's fields for it in `labels`. With the picker's `copies`, each link's copy
    group, one photo of each group is kept, the first that can be, and the one kept has a
    face if any copy does; a link of a group is also the same photo at any other size.
    Without them, as for the page's declared photos, every link is kept. `faces` are the
    links the picker marked with a face; without them, or for the `unnoted` links it didn't
    note, each photo kept is given its Face note by a call of its own. A link that can't be
    fetched is fetched `as_given` instead, when that names another link for it. Gives back
    each one that was skipped, with why.

    A link the picker saw only small (`seen_small`) is kept as seen small, to be labelled
    again from its own file (jobs.library_items.add_kept_photos), and the picker's copy
    groups don't count for it: it is a copy of a kept photo, or a kept photo seen small is a
    copy of it, only when their files look alike (photos.alike).

    A page read again, as after a crash or by a second read of the same page, only adds the
    photos the job doesn't have yet: one at a link already kept, or with `copies` one in a
    copy group a kept photo was kept for, is left out. Photos already kept are never deleted
    or changed, so their numbers and what the plan marked on them stay."""
    page_photos = (
        job.product.photos.exclude(source_url="").filter(from_video=None).order_by("position")
    )
    links = set(page_photos.values_list("source_url", flat=True))
    # The photo kept for each link of its copy group, by what its links share at every size.
    kept_for: dict[str, ProductPhoto] = {}
    for had in page_photos:
        _keep_for_its_copies(kept_for, had, [had.source_url, *had.copy_links])
    # Each kept photo's fingerprint: only needed when a link was seen small, so a read with
    # none reads no kept file again.
    prints: list[tuple[int, ProductPhoto]] = []
    if seen_small:
        for had in page_photos:
            if (kept_print := photos.fingerprint_of(file_store.read(had.file))) is not None:
                prints.append((kept_print, had))
    this_read: list[tuple[ProductPhoto, bool, tuple[int, int] | None]] = []
    count = page_photos.count()
    skipped = []
    for url in urls:
        if count >= page.MAX_PHOTOS:
            break
        if url in links:
            continue
        group = list(copies.get(url, (url,))) if copies is not None else []
        if url in seen_small:
            group = [url]
        else:
            group = [link for link in group if link not in seen_small]
        if copies is not None and (copy := _kept_copy(kept_for, [url, *group])) is not None:
            _merge_face(copy, url, faces)
            continue
        try:
            photo = _photo_at(url, (as_given or {}).get(url))
        except (page.PageUnreadable, OutsideServiceDown) as error:
            skipped.append(SkippedPhoto(url, str(error).rstrip(".") + "."))
            continue
        # Only formats the models can read, so every kept photo can be shown to them: judged
        # by its bytes, any other picture Pillow opens is kept as a PNG.
        made_readable = photos.readable(photo.content)
        if made_readable is None:
            skipped.append(
                SkippedPhoto(
                    url,
                    f"It came back as {photo.content_type or 'an unknown type'}, "
                    f"not a {IMAGE_TYPE_NAMES} image.",
                )
            )
            continue
        content, content_type = made_readable
        size = photos.size_of(content)
        if size is not None and min(size) < photos.SMALLEST_PHOTO:
            skipped.append(
                SkippedPhoto(
                    url, f"It's only {size[0]} by {size[1]} px, too small to be a product photo."
                )
            )
            continue
        fingerprint = photos.fingerprint_of(content) if seen_small else None
        if (
            fingerprint is not None
            and (copy := _alike_kept(prints, fingerprint, any_kept=url in seen_small)) is not None
        ):
            _merge_face(copy, url, faces)
            continue
        count += 1
        links.add(url)
        has_face = url in faces if faces is not None and url not in unnoted else None
        kept = _prepare_photo(
            job,
            None,
            content,
            content_type,
            source_url=url,
            has_face=bool(has_face),
            picked_as=(labels or {}).get(url),
            copy_links=group,
            seen_small=url in seen_small,
        )
        this_read.append((kept, has_face is None, size))
        _keep_for_its_copies(kept_for, kept, [url, *group])
        if fingerprint is not None:
            prints.append((fingerprint, kept))
    to_note = [photo for photo, needs_note, _ in this_read if needs_note]

    def face_in(photo: ProductPhoto) -> bool:
        return note_face(job, photo.source_url, photo.file, remember_failure=True)

    with page_photo_answers(face_in, to_note) as noted:
        for prepared, needs_note, size in this_read:
            if needs_note:
                found_face = next(noted)
                prepared.has_face = prepared.has_face or found_face
            saved = save_prepared_photo(prepared)
            _note_tiny_page_photo(job, saved, size)
    return skipped


def _alike_kept(
    prints: Sequence[tuple[int, ProductPhoto]], fingerprint: int, *, any_kept: bool
) -> ProductPhoto | None:
    """The kept photo whose file looks like the one with `fingerprint`, if one does: among
    every kept photo when `any_kept` (the new one was seen small), else among the kept photos
    seen small only, as the picker's copy groups decide the rest."""
    return next(
        (
            kept
            for kept_print, kept in prints
            if (any_kept or kept.seen_small) and photos.alike(fingerprint, kept_print)
        ),
        None,
    )


def _keep_for_its_copies(
    kept_for: dict[str, ProductPhoto], kept: ProductPhoto, group: Sequence[str]
) -> None:
    """Note `kept` as the photo kept for every link of its copy `group`."""
    for link in group:
        kept_for.setdefault(photos.same_key(link), kept)


def _kept_copy(kept_for: Mapping[str, ProductPhoto], group: Sequence[str]) -> ProductPhoto | None:
    """The photo already kept for any link of a copy `group`, if one is."""
    return next((kept_for[key] for key in map(photos.same_key, group) if key in kept_for), None)


# How far, in seconds, a look frame's second may be from the pulled frame it names.
MOST_SECONDS_OFF = 0.5


def save_video_pictures(
    job: Job,
    video: ProductVideo,
    kept: Sequence[Mapping[str, Any]],
    frames: Sequence[Mapping[str, Any]],
) -> list[ProductPhoto]:
    return [
        save_prepared_photo(photo) for photo in prepare_video_pictures(job, video, kept, frames)
    ]


def prepare_video_pictures(
    job: Job,
    video: ProductVideo,
    kept: Sequence[Mapping[str, Any]],
    frames: Sequence[Mapping[str, Any]],
) -> list[ProductPhoto]:
    """Prepare the photo rows for kept moments ({second, shows}), using each nearby pulled
    frame ({key, second}) and its Face note. Skip moments without a matching frame and frames
    that repeat an existing page photo or another picture from the video."""
    seen = [
        photos.fingerprint_of(file_store.read(photo.file))
        for photo in job.product.photos.exclude(source_url="")
    ]
    saved: list[ProductPhoto] = []
    for moment in kept:
        second = float(moment["second"])
        frame = min(frames, key=lambda frame: abs(float(frame["second"]) - second), default=None)
        if frame is None or abs(float(frame["second"]) - second) > MOST_SECONDS_OFF:
            continue
        content = file_store.read(str(frame["key"]))
        fingerprint = photos.fingerprint_of(content)
        if fingerprint is not None and any(
            other is not None and photos.alike(fingerprint, other) for other in seen
        ):
            continue
        seen.append(fingerprint)
        saved.append(
            _prepare_photo(
                job,
                None,
                content,
                "image/jpeg",
                source_url=video.source_url,
                has_face=None,
                from_video=video,
                at_second=float(frame["second"]),
                note=str(moment["shows"]),
                pixel_note=frame.get("pixel_note"),
            )
        )
    return saved


def _photo_at(url: str, as_given: str | None) -> page.Download:
    """The photo at `url`, else at `as_given`; the error from `url` if neither can be had."""
    try:
        return page.download(url, max_bytes=page.MAX_PHOTO_BYTES, what="product photo")
    except page.PageUnreadable, OutsideServiceDown:
        if not as_given:
            raise
        try:
            return page.download(as_given, max_bytes=page.MAX_PHOTO_BYTES, what="product photo")
        except page.PageUnreadable, OutsideServiceDown:
            pass
        raise


def _merge_face(kept: ProductPhoto, url: str, faces: frozenset[str] | None) -> None:
    """Keep a copy's face mark on a photo being saved in this read."""
    if kept.pk is None and faces is not None and url in faces:
        kept.has_face = True


def keep_photo(
    job: Job,
    position: int | None,
    content: bytes,
    content_type: str,
    *,
    source_url: str = "",
    has_face: bool | None = False,
    from_video: ProductVideo | None = None,
    at_second: float | None = None,
    note: str = "",
    pixel_note: str | None = None,
    picked_as: PictureLabel | None = None,
    copy_links: Sequence[str] = (),
    seen_small: bool = False,
) -> ProductPhoto:
    """Store a product photo with the job, with its Face note, or with None, noted by a call
    of its own. An uploaded photo has no source link. A video picture is kept with the video
    it was cut `from_video`, its second there and its one-line `note`. A page photo the
    picker kept has the fields it was `picked_as` and the links of its copy group, and
    whether the picker saw it only small (`seen_small`), so it is labelled again from its
    file."""
    kept = save_prepared_photo(
        _prepare_photo(
            job,
            position,
            content,
            content_type,
            source_url=source_url,
            has_face=has_face,
            from_video=from_video,
            at_second=at_second,
            note=note,
            pixel_note=pixel_note,
            picked_as=picked_as,
            copy_links=copy_links,
            seen_small=seen_small,
        ),
        position,
    )
    _note_tiny_page_photo(job, kept, photos.size_of(content))
    return kept


def _note_tiny_page_photo(job: Job, kept: ProductPhoto, size: tuple[int, int] | None) -> None:
    if (
        kept.source_url
        and kept.from_video_id is None
        and size is not None
        and max(size) < photos.TINY_SIDE
    ):
        notices.post_notice(
            job,
            notices.TINY_PAGE_PHOTO,
            f"Page photo {kept.position} is only {size[0]}x{size[1]} pixels after asking for its "
            f"full size: {kept.source_url}",
            Message.Level.INFO,
        )


def _prepare_photo(
    job: Job,
    position: int | None,
    content: bytes,
    content_type: str,
    *,
    source_url: str,
    has_face: bool | None,
    from_video: ProductVideo | None = None,
    at_second: float | None = None,
    note: str = "",
    pixel_note: str | None = None,
    picked_as: PictureLabel | None = None,
    copy_links: Sequence[str] = (),
    seen_small: bool = False,
) -> ProductPhoto:
    extension = mimetypes.guess_extension(content_type) or ""
    stem = position if position is not None else uuid4().hex
    key = file_store.save(f"jobs/{job.pk}/photos/{stem}{extension}", content)
    if has_face is None:
        # A video's pictures share its link, so each is named by its second too.
        source = source_url if from_video is None else f"{source_url} at {at_second:g} s"
        has_face = note_face(job, source, key)
    if pixel_note is None:
        pixel_note = photo_quality.pixel_note(job, key, content)
    return ProductPhoto(
        product=job.product,
        source_url=source_url,
        file=key,
        has_face=has_face,
        from_video=from_video,
        at_second=at_second,
        note=note,
        pixel_note=pixel_note,
        kind=picked_as.kind if picked_as else "",
        side=picked_as.side if picked_as else "",
        alone=picked_as.alone if picked_as else "",
        colour=picked_as.colour if picked_as else "",
        target=picked_as.target if picked_as else "",
        option=picked_as.option if picked_as else "",
        label=picked_as.label if picked_as else "",
        printed_text=picked_as.printed_text if picked_as else "",
        copy_links=list(copy_links),
        seen_small=seen_small,
    )


def save_prepared_photo(photo: ProductPhoto, position: int | None = None) -> ProductPhoto:
    """Assign a photo's position and save it after its file and notes are ready."""
    with transaction.atomic():
        product = lock_picture_positions(photo.product_id)
        if position is None:
            position = (product.photos.aggregate(last=Max("position"))["last"] or 0) + 1
        photo.position = position
        photo.save(force_insert=True)
    return photo


def keep_attached_photo(job: Job, file: str, *, has_face: bool) -> ProductPhoto:
    """Keep an already stored owner upload as a product photo at its existing file key."""
    return save_prepared_photo(
        ProductPhoto(
            product=job.product,
            file=file,
            has_face=has_face,
            pixel_note=photo_quality.pixel_note(job, file),
        )
    )


def note_face(job: Job, source: str, key: str, *, remember_failure: bool = False) -> bool:
    """Whether the photo in the file store at `key` shows a stranger's face, by a call of its
    own: for a photo the picker never saw. `source` names it by where it came from, so a page
    read again pays for nothing twice though its photos are stored again under new keys. A
    failed call counts as a face, the safe side: such a photo is only used when no other shows
    what's needed. That fallback is recorded for the developer. A page read also keeps the
    source on the notice so a restart can use the safe result before the photo has been saved."""
    if (
        remember_failure
        and Job.with_dropped.filter(
            pk=job.pk,
            ad_warnings__contains=[{"kind": notices.FACE_NOT_NOTED.name, "photo_source": source}],
        ).exists()
    ):
        return True
    try:
        noted = call_model(
            job=job,
            purpose="note_face",
            instructions=photos.NOTE_FACE_INSTRUCTIONS,
            handoff=photos.FaceNoteHandoff(photo=source),
            output=photos.FaceNote,
            images=[Image("Photo", key)],
            pay_once=True,
            images_may_move=True,
        )
    except (
        UnusableReply,
        OutsideServiceDown,
        UnreadableImage,
        BlockedBySafetyFilter,
        ModelRequestFailed,
    ) as error:
        logger.warning("Job %s: photo %s's face note failed (%s)", job.pk, source, error)
        post_notice(
            job,
            notices.FACE_NOT_NOTED,
            FACE_NOT_NOTED,
            Message.Level.PROBLEM,
            photo_source=source if remember_failure else None,
        )
        return True
    return noted.has_face


# What is recorded for the developer when a photo's face note failed, so it counts as showing a
# face: the shop owner can't act on it (spec #272).
FACE_NOT_NOTED = (
    "Checking whether one of the product's photos shows a stranger's face didn't work this "
    "time, so it counts as showing one: it is used only when no other photo shows what the ad "
    "needs."
)


def _library_numbers(job: Job) -> set[int]:
    """The numbers of the pictures in `job`'s library, which a plan's scenes name."""
    return set(job.product.library.values_list("number", flat=True))


def moments_by_video(job: Job) -> dict[int, int]:
    """How many moments each of `job`'s watched page videos has, by the video's number."""
    return {
        video.position: len(watched.moments)
        for video in job.product.videos.filter(watched__isnull=False)
        if (watched := watch_of(video)) is not None
    }


@dataclass
class _PhotosOfPictures:
    """The product photo, by position, of each library picture a plan or a rewrite names
    for its needs and colour photos, and the pictures named that have none. A recoloured
    picture is never in the ad's colour as its photo: that photo is another colour."""

    positions: dict[int, int]
    recoloured: set[int]
    without_a_photo: dict[str, list[int]] = field(
        default_factory=lambda: {"need": [], "colour": []}
    )

    def photos(self, numbers: Sequence[int], use: Literal["need", "colour"]) -> list[int]:
        """The positions of the photos library pictures `numbers` are, in order, each once:
        a picture with no product photo for `use` is left out and noted."""
        kept: list[int] = []
        for number in numbers:
            position = self.positions.get(number)
            if use == "colour" and number in self.recoloured:
                position = None
            if position is None:
                if number not in self.without_a_photo[use]:
                    self.without_a_photo[use].append(number)
            elif position not in kept:
                kept.append(position)
        return kept

    def colour_numbers(self, marked: Collection[int]) -> list[int]:
        """The library numbers of the pictures whose photo is marked in the ad's colour."""
        return [
            number
            for number, at in self.positions.items()
            if at in marked and number not in self.recoloured
        ]

    def needs(self, needs: Sequence[Need]) -> list[dict[str, Any]]:
        """`needs` as a Scene stores them, by photo position: a need whose pictures have no
        product photo is left out."""
        stored = [
            {**need.model_dump(), "photos": self.photos(need.photos, "need")} for need in needs
        ]
        return [need for need in stored if need["photos"]]

    def tell(self, job: Job) -> None:
        """Tell the chat in red, with its warning line, of the pictures named that have no
        product photo for what they were named for, once for the same pictures."""
        for use, numbers in self.without_a_photo.items():
            if not numbers:
                continue
            one = len(numbers) == 1
            named = (
                f"Library picture{'' if one else 's'} "
                f"{', '.join(str(number) for number in sorted(numbers))} "
                f"{'has' if one else 'have'}"
            )
            text = (
                f"{named} no product photo a starting picture can be made from, so "
                f"{'it is' if one else 'they are'} left out of the photos the scenes need."
                if use == "need"
                else f"{named} no product photo of {'its' if one else 'their'} own, so "
                f"{'it isn' if one else 'they aren'}'t marked as showing the ad's colour."
            )
            if all(warning["text"] != text for warning in warnings_for_ad(job)):
                post_notice(job, notices.NO_PHOTO_FOR_A_PICTURE, text, Message.Level.PROBLEM)


def _photos_of_pictures(job: Job) -> _PhotosOfPictures:
    return _PhotosOfPictures(
        library_sheets.photo_positions(job), library_sheets.recoloured_numbers(job)
    )


def _labelled(photo: ProductPhoto, picked_by: list[int]) -> Image:
    """A photo as the fact check is shown it: by its number, and a frame cut from a page
    video also by that video, the second it was cut at, the scenes in `picked_by` that picked
    it and what it shows."""
    label = f"Photo {photo.position}"
    if photo.from_video is not None:
        picked = (
            f", picked by scene{'s' if len(picked_by) > 1 else ''} "
            + ", ".join(str(scene) for scene in picked_by)
            if picked_by
            else ""
        )
        label += (
            f" (a frame of the product's video {photo.from_video.position} at "
            f"{photo.at_second:.1f} s{picked}: {photo.note})"
        )
    return Image(label=label, key=photo.file)


def _video_transcripts(job: Job, *, excluded_videos: Collection[int] = ()) -> list[str]:
    """What the job's product videos say, in order, including old "music only" notes."""
    return list(
        job.product.videos.exclude(position__in=excluded_videos)
        .exclude(transcript="")
        .values_list("transcript", flat=True)
    )


def _photos_to_pick_from(photos: Sequence[PhotoInAd], room: int) -> list[ProductPhoto]:
    """The product photos a starting picture's writer picks its photo from, at most `room`,
    in order: every one when they fit, else those in the ad's colour first, then the page's,
    those cut from its videos and the shop owner's. A job keeps up to page.MAX_PHOTOS page
    photos, more with its video pictures, and a model takes at most clip_judge.MOST_PICTURES
    pictures in one ask."""
    kept = sorted(
        photos,
        key=lambda photo: (
            not photo.shows_product_colour,
            1 if photo.from_video_id is not None else 0 if photo.source_url else 2,
            photo.position,
        ),
    )[:room]
    return [photo for photo in photos if photo in kept]


PORTRAIT_PROMPT = """\
A photorealistic vertical portrait of the person who presents a video ad, looking \
straight at the camera with a friendly expression, head and shoulders in frame, lit \
naturally. Not a real, famous person. No text, logos or products in the picture. The \
person: {who}"""


WORN_CAST_PROMPT = (
    "Draw a candid, photorealistic vertical picture with unretouched skin. Show the whole "
    "person from head to feet, facing the camera at eye level, wearing the product in plain, "
    "even light."
)


def _who_the_person_is(job: Job) -> str:
    """The person as the portrait's prompt describes them: the plan's gender first, then
    its looks, so the picture model never picks a gender at random. A job planned before
    the plan said the gender has only the looks."""
    if not job.person_gender:
        return job.person_looks
    return f"a {job.person_gender}. {job.person_looks}"


# How a voice description already says the speaker's gender, by the plan's gender: it
# opens by naming the speaker ("A warm, relaxed woman ...", "A calm male voice ..."), or
# names a gendered voice anywhere ("... a woman's voice"). A gender word used for
# something else ("like a men's grooming coach", "not too masculine") doesn't count.
_SAYS_THE_GENDER = {
    gender: re.compile(
        rf"^\W*an?\s+(?:[\w,'-]+\s+){{0,5}}?(?:{words})\b"
        rf"|\b(?:{words})(?:'s)?\s+(?:voice|speaker|narrator|presenter)\b",
        re.IGNORECASE,
    )
    for gender, words in (
        ("woman", "woman|female|feminine"),
        ("man", "man|male|masculine"),
    )
}


def voice_words(job: Job) -> str:
    """The voice as H3 is told it, described once: the plan's description, with the plan's
    gender put in front when the description doesn't already say it, so an off-camera
    clip never leaves H3 to pick a gender at random. A job planned before the plan said
    the gender has only the description."""
    return voice_description(job.person_voice, job.person_gender)


def voice_description(voice: str, gender: str) -> str:
    """The same voice words for saved scenes and proposed plans."""
    voice = voice.strip()
    says_it = _SAYS_THE_GENDER.get(gender)
    if says_it is None or says_it.search(voice):
        return voice
    return f"a {gender}'s voice. {voice}"


def scene_speech(scene: Scene) -> tuple[str, str, bool]:
    """Voice words, gender and camera placement for this scene's line."""
    if scene.people is None:
        on_camera = scene.sound == "speaking" or (
            not scene.sound and scene.kind == Scene.Kind.TALKING
        )
        return (
            voice_words(scene.job) if scene.line else "",
            scene.job.person_gender,
            on_camera,
        )
    from .cast import speaker

    member = speaker(scene)
    if member is None or not scene.line:
        return "", "", False
    return (
        voice_description(member.voice, member.gender),
        member.gender,
        member.name in scene.people,
    )


def _older_voice_words(job: Job) -> str:
    """The voice words older clips kept in their sent list, so a clip filmed before the
    voice words said the gender once doesn't turn stale with no voice change."""
    if not job.person_gender:
        return job.person_voice
    return f"A {job.person_gender}'s voice. {job.person_voice}"


def create_person(job: Job, *, photo: str | None = None) -> ProducedItem:
    """Keep the owner's photo or draw the first portrait; H3 uses the plan's voice words.

    Only what the job doesn't have yet is made, so run again it pays for nothing new, and
    what was paid for before a worker stopped is kept rather than paid for again."""
    portrait = latest(job, ProducedItem.Kind.PORTRAIT)
    if portrait is not None:
        return portrait
    if photo is None:
        paid_for = _paid_for_before(job, "draw_person")
        if paid_for:
            photo = paid_for["file"]
        else:
            with step_lines.showing(job, step_lines.MAKING_PERSON):
                photo = draw_picture(
                    job=job,
                    purpose="draw_person",
                    prompt=PORTRAIT_PROMPT.format(who=_who_the_person_is(job)),
                )
    return ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.PORTRAIT, file=photo)


def remake_person(
    job: Job,
    *,
    look: bool,
    instruction: str,
    call: ToolCall,
    photo: str | None = None,
) -> ProducedItem | None:
    """Keep the supplied photo as the portrait, or draw it from the plan and instruction.
    H3's voice words are saved by the producer after owner approval; no voice file is made.
    Return the portrait, or None when only voice words changed.

    Run again, as after a worker stopped, it pays for nothing `call` already paid for."""
    if not look:
        return None
    file = remade_portrait_file(job, call, instruction=instruction, photo=photo)
    return _job_version(job, ProducedItem.Kind.PORTRAIT, file=file)


def remade_portrait_file(
    job: Job,
    call: ToolCall,
    *,
    instruction: str,
    photo: str | None,
    member: CastMember | None = None,
) -> str:
    """Recover a paid picture, keep the owner's file, or draw the saved person."""
    paid_for = _paid_for_before(job, "draw_person", charged_to=call)
    if paid_for:
        return str(paid_for["file"])
    if photo is not None:
        return photo
    direction = instruction.strip()
    who = _who_the_person_is(job) if member is None else f"{member.identity()}. {member.looks}"
    with step_lines.showing(job, step_lines.MAKING_PERSON):
        if member is not None and member.wears_product:
            return _draw_worn_cast(job, member, who, direction)
        prompt = f"The person: {who}\n{direction}" if direction else PORTRAIT_PROMPT.format(who=who)
        return draw_picture(job=job, purpose="draw_person", prompt=prompt)


def _draw_worn_cast(job: Job, member: CastMember, who: str, direction: str) -> str:
    originals = library_items.originals(job)
    by_number = {item.number: item for item in originals}
    prompt = f"{WORN_CAST_PROMPT} The person: {who}"
    pictures: list[str] = []
    if member.worn_photo is not None:
        worn = library_items.worn_shop_photo(member.worn_photo, originals)
        if worn is None:
            from agents.loop import Refused

            raise Refused(
                "Choose an original shop photo of someone wearing this ad's option for "
                f'"{member.name}", or clear the worn photo.'
            )
        pictures.append(worn.file)
        prompt += (
            " Use Image 1 for body proportions, fit and how the product hangs. "
            "Draw a new face in the planned age and style."
        )
    product_photos = [
        by_number[number].file for number in job.product_photos if number in by_number
    ]
    pictures.extend(product_photos)
    if pictures:
        prompt += " Match the exact product design, colour and lettering in its references."
    if direction:
        prompt += f"\nRequested change: {direction}"
    if pictures:
        return edit_picture(
            job=job, purpose="draw_person", prompt=prompt, pictures=list(dict.fromkeys(pictures))
        )
    return draw_picture(job=job, purpose="draw_person", prompt=prompt)


def keep_cast_portrait(job: Job, name: str, file: str) -> ProducedItem:
    """Publish a prepared portrait inside the same state change as its cast entry and receipt."""
    return _job_version(job, ProducedItem.Kind.PORTRAIT, file=file, cast_name=name)


def _job_version(job: Job, kind: ProducedItem.Kind, **made: Any) -> ProducedItem:
    """The job's next version of `kind`, as `made`; the newest when it is already that, as
    when it was kept before the worker stopped."""
    newest = latest(job, kind)
    if newest is not None and all(getattr(newest, key) == value for key, value in made.items()):
        return newest
    return ProducedItem.objects.create(
        job=job, kind=kind, version=(newest.version + 1) if newest else 1, **made
    )


def _paid_for_before(
    job: Job, purpose: str, *, charged_to: ToolCall | None = None, **asked: Any
) -> dict[str, Any] | None:
    """What a call for `purpose` made before the worker stopped, if it was paid for but not
    kept: for the job, or for the tool call it was `charged_to`, and only one `asked` as
    given, as a voice's measuring by its voice. Every call is recorded as soon as it
    succeeds, so a restart reuses what it made."""
    call = _paid_calls(job, purpose, charged_to=charged_to).filter(**asked).last()
    return call.output if call else None


def _paid_calls(
    job: Job, purpose: str, *, charged_to: ToolCall | None = None
) -> QuerySet[ModelCall]:
    """Every call for `purpose` that succeeded, oldest first: for the job, or for the tool
    call it was `charged_to`."""
    calls = job.model_calls.filter(purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED)
    if charged_to is not None:
        calls = calls.filter(tool_call=charged_to)
    return calls


@dataclass(frozen=True)
class PlanningProblem:
    """A finding from a planning check to give to the Producer."""

    about: Literal["line", "line_length", "owner_line_length", "ad_length"]
    detail: str
    reason: str
    # The scene the producer must fix.
    scene: Scene | None = None


@dataclass(frozen=True)
class PlanReview:
    problems: list[PlanningProblem]
    duration: float | None
    fact_error: Exception | None


def run_checks(job: Job, *, save_review: bool = True) -> PlanReview:
    """Review facts and report timing from the current plan, even if facts are unverified."""

    fact_error = None
    try:
        facts = fact_findings(
            job,
            overlays_only=job.words_page is None and legacy_silent_plan(job),
            save_review=save_review,
        )
    except (
        BlockedBySafetyFilter,
        UnusableReply,
        OutsideServiceDown,
        UnreadableImage,
        ReferencePhotoUnusable,
        NotSetUp,
        RefusedForMoney,
    ) as error:
        facts = []
        fact_error = error
    job.refresh_from_db(fields=["target_seconds", "status", "words_page"])
    scenes = list(job.scenes.all())
    duration = ad_seconds(
        [_estimated_scene_seconds(scene) for scene in scenes],
        end_card_seconds=job.words_page["end_card_seconds"] if job.words_page else END_CARD_SECONDS,
    )
    timing = [finding for scene in scenes if (finding := _line_length_finding(scene))]
    if save_review and not timing and job.status != Job.Status.READY_TO_RENDER:
        job.status = Job.Status.READY_TO_RENDER
        job.save(update_fields=["status"])
    if length_finding := target_length_finding(duration, job.target_seconds):
        timing.append(
            PlanningProblem(
                about="ad_length",
                detail=length_finding,
                reason=f"The target allows up to {LENGTH_ALLOWANCE_SECONDS} seconds extra.",
            )
        )
    return PlanReview([*facts, *timing], duration, fact_error)


def fact_findings(
    job: Job, *, overlays_only: bool = False, save_review: bool = True
) -> list[PlanningProblem]:
    """Check current unreviewed work and return all outstanding factual findings."""
    conversation = _conversation(job, for_fact_check=True)
    excluded_videos = _reference_video_positions(job)
    owner_words = [message.text for message in conversation if message.by == "user"]
    evidence_source = (
        {"owner_words": owner_words, "excluded_videos": sorted(excluded_videos)}
        if excluded_videos
        else owner_words
    )
    evidence = hashlib.sha256(json.dumps(evidence_source).encode()).hexdigest()
    scenes = list(job.scenes.order_by("number"))
    pending: dict[int, tuple[LineToCheck, str]] = {}
    for scene in scenes:
        given = _fact_input_for(scene, overlays_only=overlays_only)
        if given is None:
            continue
        signature = _fact_input_hash(given)
        if not _fact_review_is_current(scene, given, signature, evidence):
            pending[scene.pk] = (given, signature)

    lines = [
        given
        for given, _ in pending.values()
        if not overlays_only or given.overlay or given.end_card_line is not None
    ]
    check = (
        _ask_fact_check(job, lines, conversation, pay_once=True, excluded_videos=excluded_videos)
        if lines
        else None
    )
    verdicts = {verdict.scene: verdict for verdict in check.lines} if check is not None else {}
    if pending:
        # Keep the paid receipt outside this transaction. If saving stops halfway, the same
        # full batch is still pending and replays that receipt. A concurrent edit is left alone.
        with transaction.atomic() if save_review else nullcontext():
            if save_review:
                current = Job.with_dropped.select_for_update().get(pk=job.pk)
                scenes = list(current.scenes.select_for_update().order_by("number"))
            for scene in scenes:
                asked = pending.get(scene.pk)
                if asked is None:
                    continue
                given, signature = asked
                current_given = _fact_input_for(scene, overlays_only=overlays_only)
                if current_given is None or signature != _fact_input_hash(current_given):
                    continue
                verdict = verdicts.get(given.scene)
                scene.fact_checked = verdict is None or verdict.verdict == "ok"
                scene.fact_check_input = signature
                if not scene.fact_checked and verdict is not None:
                    scene.fact_problems.append(
                        {
                            "wrong": verdict.wrong,
                            "problem": verdict.problem,
                            "page_says": verdict.page_says,
                            "owner_evidence": evidence,
                        }
                    )
                if save_review:
                    scene.save(update_fields=["fact_checked", "fact_check_input", "fact_problems"])

    findings = []
    for scene in scenes:
        given = _fact_input_for(scene, overlays_only=overlays_only)
        if given is None:
            continue
        if not _fact_review_is_current(scene, given, _fact_input_hash(given), evidence):
            continue
        problem = _last_fact_problem(scene, evidence)
        if problem is not None:
            findings.append(
                PlanningProblem(
                    about="line",
                    detail=f"Scene {scene.number}: {problem['problem']}",
                    reason=f"The page says: {problem['page_says']}",
                    scene=scene,
                )
            )
    return findings


def _fact_input_hash(given: LineToCheck) -> str:
    # Renumbering doesn't change the review, but moving the end card to a different scene does.
    return hashlib.sha256(given.model_dump_json(exclude={"scene"}).encode()).hexdigest()


def _fact_review_is_current(
    scene: Scene, given: LineToCheck, signature: str, evidence: str
) -> bool:
    if scene.fact_check_input:
        if scene.fact_check_input != signature:
            return False
    elif (scene.job.end_card or scene.kind == Scene.Kind.TEXT) and given.end_card_line is not None:
        # Before these receipts, a verdict on the last scene might cover only the planned text.
        return False
    return scene.fact_checked or _last_fact_problem(scene, evidence) is not None


def _last_fact_problem(scene: Scene, evidence: str) -> dict[str, Any] | None:
    """Reuse a saved finding until the scene or the owner's evidence changes."""
    if not scene.fact_checked and scene.fact_problems:
        last = scene.fact_problems[-1]
        # A pre-upgrade row can already have received a rewrite and need a fresh check.
        if not last.get("rewritten", False) and last.get("owner_evidence", evidence) == evidence:
            return cast(dict[str, Any], last)
    return None


def check_words_page(job: Job, words: list[str]) -> str:
    """Report claims in the retained, rendered page without changing the page or script."""
    if not words:
        return "The words page has no readable text to check."
    checked = _ask_fact_check(
        job,
        [LineToCheck(scene=0, line="", overlay="\n".join(words))],
        _conversation(job, skip_attachment_only_agent_messages=True, for_fact_check=True),
        pay_once=True,
    )
    verdict = checked.lines[0]
    if verdict.verdict == "ok":
        return "The fact check reported no problems in the words page."
    return f"Words page fact check: {verdict.problem} What the shop page says: {verdict.page_says}"


def _ask_fact_check(
    job: Job,
    lines: list[LineToCheck],
    conversation: list[ChatMessage],
    *,
    pay_once: bool = False,
    excluded_videos: set[int] | None = None,
) -> FactCheck:
    """Have `lines`, and what their scenes show, checked against the page and what the user
    said. With `pay_once`, a check already made with the same evidence is answered from its
    record."""
    if excluded_videos is None:
        excluded_videos = _reference_video_positions(job)
    showing = [line.scene for line in lines if line.shows]
    # What a scene shows may be supported by how the product looks in its photos: those in
    # the ad's colour, and those the scenes picked from the library (spec #210 point 11),
    # among them the frames cut from the page videos, which show how the shop uses it. A
    # script where the person talks throughout is checked on text alone.
    positions = library_sheets.photo_positions(job) if showing else {}
    ad_photos = photos_for_ad(job).exclude(from_video__position__in=excluded_videos)
    if excluded_videos and positions:
        kept_positions = set(ad_photos.values_list("position", flat=True))
        positions = {
            item: position for item, position in positions.items() if position in kept_positions
        }
    picked_by: dict[int, list[int]] = {}
    for scene in job.scenes.filter(number__in=showing).order_by("number"):
        for picture in scene.scene_pictures:
            position = positions.get(picture["number"])
            if position is not None and scene.number not in picked_by.get(position, []):
                picked_by.setdefault(position, []).append(scene.number)
    # A plan may mark no photo in the ad's colour: then every photo that fits is shown, with
    # the scenes' own picks always among them.
    marked = ad_photos.filter(shows_product_colour=True).exists()
    photos: list[ProductPhoto] = []
    if showing:
        if marked:
            shown = Q(shows_product_colour=True)
        else:
            fits = _photos_to_pick_from(
                list(ad_photos.order_by("position")), clip_judge.MOST_PICTURES - len(picked_by)
            )
            shown = Q(position__in=[photo.position for photo in fits])
        photos = list(
            ad_photos.filter(shown | Q(position__in=picked_by))
            .select_related("from_video")
            .order_by("position")
        )
    video_positions = (
        set(
            job.product.videos.exclude(position__in=excluded_videos).values_list(
                "position", flat=True
            )
        )
        if excluded_videos
        else None
    )
    handoff = FactCheckHandoff(
        page_text=page.for_model(job.product.page_text),
        conversation=conversation,
        product_colour=job.product_colour,
        lines=lines,
        video_transcripts=_video_transcripts(job, excluded_videos=excluded_videos),
        video_moments=library_sheets.moments_text(job, positions=video_positions),
    )
    numbers = [line.scene for line in lines]
    output = fact_check_for(numbers, showing=showing)
    planned_scenes = list(
        job.scenes.filter(number__in=numbers)
        .exclude(on_screen="")
        .order_by("number")
        .values_list("number", flat=True)
    )
    instructions = FACT_CHECK_INSTRUCTIONS
    if planned_scenes:
        named = ", ".join(map(str, planned_scenes))
        instructions += f"\nFor scenes {named} from the plan form, also apply these rules.\n"
        instructions += PLAN_FORM_FACT_RULES
    instructions = presenter_words(job.person_gender).render(instructions)

    def ask(images: list[Image]) -> FactCheck:
        return call_model(
            job=job,
            purpose="fact_check",
            instructions=instructions,
            handoff=handoff,
            output=output,
            images=images,
            pay_once=pay_once,
        )

    checked, left_out = past_the_safety_filter(
        ask, [_labelled(photo, picked_by.get(photo.position, [])) for photo in photos]
    )
    if left_out:
        post_left_out_by_the_filter(
            job, [image.label for image in left_out], "the script's facts were checked"
        )
    return checked


def _reference_video_positions(job: Job) -> set[int]:
    """Keep a dual-use attachment's library watch available for movement, away from facts."""
    if job.session_id is None:
        return set()
    files = ReferenceAdBreakdown.objects.filter(session_id=job.session_id).values("file")
    return set(job.product.videos.filter(file__in=files).values_list("position", flat=True))


def _fact_input_for(scene: Scene, *, overlays_only: bool) -> LineToCheck | None:
    given = _to_check(scene, overlays_only=overlays_only)
    if scene.kind == Scene.Kind.TEXT and not (given.end_card_line or given.end_card_price):
        # Review a text cut's visible words through the words page.
        return None
    return given


def _to_check(scene: Scene, *, overlays_only: bool = False) -> LineToCheck:
    """The scene's claims, including legacy on-screen words when the ad displays them."""
    has_words_page = scene.job.words_page is not None
    text_only = scene.kind == Scene.Kind.TEXT
    overlays_only = overlays_only or text_only
    end_line, end_price = (
        _end_card_words(scene.job) if not has_words_page and _is_last(scene) else (None, None)
    )
    return LineToCheck(
        scene=scene.number,
        line="" if overlays_only else scene.line,
        shows=None if overlays_only else scene.shows or None,
        usage=None if overlays_only else scene.usage or None,
        result=None if overlays_only else scene.result or None,
        overlay=None if has_words_page or text_only else scene.overlay or None,
        end_card_line=end_line,
        end_card_price=end_price,
    )


def _end_card_words(job: Job) -> tuple[str, str]:
    """The words the viewer sees on a stored card, or the legacy planned line and price."""
    if not job.end_card:
        return job.end_card_line, job.end_card_price
    parts = CardParts.model_validate(job.end_card).drawn()
    words: list[str] = []
    price = ""
    for part in parts:
        if part.kind in PICTURES:
            continue
        if part.kind == PartKind.PRICE:
            price = part.text
            words.extend(
                value
                for value in (part.old_price, f"{part.percent}% off" if part.percent else "")
                if value
            )
        elif part.kind == PartKind.SALE_END and part.ends:
            words.append(sale_end_words(part.ends))
        else:
            words.append(part.text)
    return "\n".join(words), price


def _is_last(scene: Scene) -> bool:
    return not scene.job.scenes.filter(number__gt=scene.number).exists()


def _estimated_scene_seconds(scene: Scene) -> float | None:
    """Time the planned cut, or estimate a legacy scene from its words."""

    if scene.seconds is not None:
        return scene.seconds
    if is_silent(scene):
        return (
            silent_scene_seconds(scene) if (scene.silent or {}).get("seconds") is not None else None
        )
    try:
        return h3_clip_seconds(count_words(scene.line))
    except ValueError:
        return None


def _line_length_finding(scene: Scene) -> PlanningProblem | None:
    if not _keeps_clip_sound(scene):
        return None
    owner_exact = keeps_exact_line(scene)
    words = count_words(scene.line)
    reason = h3_line_problem(words, cut_seconds=scene.seconds)
    if not reason and not owner_exact:
        reason = short_line_finding(words)
    if not reason:
        return None
    seconds = words / FIXED_WORDS_PER_SECOND
    if owner_exact and not fits_one_clip(scene.line):
        return _owner_line_too_long(scene, FIXED_WORDS_PER_SECOND)
    return PlanningProblem(
        about="line_length",
        detail=f"Scene {scene.number}'s line takes about {seconds:.1f} seconds to say.",
        reason=reason,
        scene=scene,
    )


def _owner_line_too_long(scene: Scene, words_per_second: float) -> PlanningProblem:
    """Hand the owner's own too-long line to the producer, to ask the owner (#793)."""
    seconds = line_seconds(scene.line, words_per_second)
    return PlanningProblem(
        about="owner_line_length",
        detail=(
            f"Scene {scene.number}'s line is the shop owner's own exact words and takes about "
            f"{seconds:.1f} seconds to say, but a scene can last at most "
            f'{LONGEST_BROLL_LINE_SECONDS} seconds: "{scene.line}"'
        ),
        reason="The owner's own words are never shortened without asking them.",
        scene=scene,
    )


def fits_one_clip(line: str) -> bool:
    """Whether `line` is short enough to say in one clip."""
    return line_seconds(line, FIXED_WORDS_PER_SECOND) <= LONGEST_BROLL_LINE_SECONDS


OWNER_SHORTENING_ATTEMPTS = 3


def shorten_owner_line(job: Job, scene: Scene) -> bool:
    """Shorten the owner's too-long line after they chose it, the owner told the old and new
    line; whether it fits one clip now."""
    for _ in range(OWNER_SHORTENING_ATTEMPTS):
        _shorten_line(job, scene, most_words_in_a_broll_line(FIXED_WORDS_PER_SECOND))
        scene.refresh_from_db()
        if fits_one_clip(scene.line):
            return True
    return False


def _shorten_line(job: Job, scene: Scene, most_words: int) -> None:
    """Apply a shorter line after the owner chooses to shorten their words."""
    shortened = call_model(
        job=job,
        purpose="shorten_line",
        instructions=SHORTEN_LINE_INSTRUCTIONS,
        handoff=ShortenLineHandoff(
            owner_words=words_to_keep(scene),
            page_text=page.for_model(job.product.page_text),
            conversation=_conversation(job),
            product_colour=job.product_colour,
            script=[_to_check(each) for each in job.scenes.all()],
            scene=scene.number,
            most_words=most_words,
        ),
        output=RewrittenLine,
    )
    line = " ".join(shortened.line.split())
    tell_line_change(
        scene, scene.line, line, "the line was too long for one clip.", words_to_keep(scene)
    )
    _new_line(scene, line)


def _new_line(scene: Scene, line: str) -> None:
    """Give the scene a rewritten line, which is fact checked again."""
    remember_line(scene)
    scene.change_line(" ".join(line.split()))
    scene.fact_checked = False
    scene.fact_check_input = ""
    scene.fact_problems = []
    scene.save(
        update_fields=[
            "line",
            "shortened_from",
            "owner_words",
            "status",
            "fact_checked",
            "fact_check_input",
            "fact_problems",
        ]
    )


def why_the_checks_passed(job: Job) -> str:
    """Describe the checks that found no problems in this plan."""

    if job.words_page is None and legacy_silent_plan(job):
        return "Every overlay and the end card match the page or what the shop owner said."
    facts = (
        "Every line matches the product page or what you told me."
        if job.produced.filter(kind="finished_ad").exists()
        else "Every line matches the product page."
    )
    if job.target_seconds is None:
        return facts
    return (
        facts.rstrip(".") + f", and the planned cuts fit your {job.target_seconds}-second target."
    )


def why_the_checks_havent_passed(job: Job) -> str | None:
    """The reason a spoken scene exceeds the video model's real limit, for plan evals."""
    for scene in job.scenes.all():
        if _keeps_clip_sound(scene) and not fits_one_clip(scene.line):
            return (
                f"scene {scene.number}'s line takes longer to say than a scene can last. "
                "Split the scene or shorten the line first."
            )
    return None


# A music-only ad can land on a beat just after its planned end. Keep the room
# previously used for product shots when asking for a new track.
MUSIC_BEAT_ROOM_SECONDS = 3

# Recognize already paid-for music made with earlier prompts.
_EARLIER_MUSIC_REQUESTS = (
    "Background music for a short video ad, with a clear beat. "
    "Use an instrumental arrangement unless the request specifies otherwise.",
    "Background music for a short video ad, played under a person speaking. "
    "Instrumental only, no vocals, no singing.",
    "Instrumental music for a short, beautiful product video ad, with no voice over it. A "
    "steady, clear beat from the first second. Instrumental only, no vocals, no singing, no "
    "spoken words.",
    "Instrumental background music for a short video ad, with a clear beat. "
    "No vocals or spoken words.",
)


def music_mood(mood: str) -> str:
    """The mood the producer gave, tidied, so moods that differ only in spacing, a capital
    first letter or a closing full stop ask for the same music."""
    mood = " ".join(mood.split()).rstrip(".")
    return mood[:1].upper() + mood[1:]


def music_prompt(mood: str) -> str:
    """Send the full brief, as tidied by `music_mood`, without another direction."""
    return mood


def music_prompts_for(mood: str) -> tuple[str, ...]:
    """The prompt to send, then old requests that can supply already paid-for music."""
    return (music_prompt(mood), *(f"{mood}. {request}" for request in _EARLIER_MUSIC_REQUESTS))


def music_seconds(job: Job) -> int:
    """Cover the plan and end card, budgeting a full clip for an untimeable legacy scene."""
    seconds = float(END_CARD_SECONDS)
    for scene in job.scenes.all():
        if scene.seconds is not None:
            seconds += scene.seconds
            continue
        if not _keeps_clip_sound(scene):
            seconds += _estimated_scene_seconds(scene) or LONGEST_CLIP_SECONDS
            continue
        clip = (
            scene.produced.filter(
                kind=ProducedItem.Kind.CLIP,
                step__status=SceneStep.Status.FINISHED,
                **SceneStep.made_for(scene, through="step__"),
            )
            .order_by("version")
            .last()
        )
        seconds += (
            clip.seconds
            if clip is not None and clip.seconds is not None
            else (_estimated_scene_seconds(scene) or LONGEST_CLIP_SECONDS)
        )
    return math.ceil(seconds)


def _keeps_clip_sound(scene: Scene) -> bool:
    # Legacy silent scenes used their filming path for the sound choice.
    return scene.sound != "music" if scene.sound else scene.kind != Scene.Kind.SILENT


def _paid_music(job: Job, prompts: tuple[str, ...], seconds: int) -> QuerySet[ModelCall]:
    return job.model_calls.filter(
        purpose="make_music",
        outcome=ModelCall.Outcome.SUCCEEDED,
        handoff__prompt__in=prompts,
        handoff__seconds__gte=seconds,
    ).order_by("-id")


def saved_music(job: Job, mood: str, seconds: int) -> ProducedItem | None:
    """Find a track for this brief and edit, including one the provider returned short."""
    prompts = music_prompts_for(mood)
    paid_files = [
        output["file"]
        for output in _paid_music(job, prompts, seconds).values_list("output", flat=True)
        if output is not None and "file" in output
    ]
    return (
        job.produced.filter(kind=ProducedItem.Kind.MUSIC, text__in=prompts)
        .filter(Q(seconds__gte=seconds) | Q(file__in=paid_files))
        .order_by("version")
        .last()
    )


def create_music(job: Job, mood: str, seconds: int) -> ProducedItem:
    """Make music in this mood as the job's next version, aiming to cover `seconds`.

    Music paid for before a worker stopped, but not kept, is kept rather than paid for
    again."""
    kept = set(job.produced.values_list("file", flat=True))
    prompts = music_prompts_for(mood)
    paid_for = _paid_music(job, prompts, seconds).values_list("handoff", "output")
    for handoff, output in paid_for:
        if output is not None and output["file"] not in kept:
            request = MusicHandoff.model_validate(handoff)
            return _keep_music(
                job, output["file"], request.prompt, output.get("seconds", request.seconds)
            )
    if not any(_keeps_clip_sound(scene) for scene in job.scenes.all()):
        seconds += MUSIC_BEAT_ROOM_SECONDS
    prompt = prompts[0]
    with step_lines.showing(job, step_lines.MAKING_MUSIC):
        track = make_music(job=job, purpose="make_music", prompt=prompt, seconds=seconds)
    return _keep_music(job, track.file, prompt, track.seconds)


def use_music_again(job: Job, music: ProducedItem) -> ProducedItem:
    """Make music made before the ad's music again, as its next version, without paying for
    it again: the ad's music is always its latest version."""
    assert music.seconds is not None, "saved music has a measured length"
    return _keep_music(job, music.file, music.text, music.seconds)


def _keep_music(job: Job, file: str, prompt: str, seconds: float) -> ProducedItem:
    last = job.produced.filter(kind=ProducedItem.Kind.MUSIC).aggregate(last=Max("version"))
    return ProducedItem.objects.create(
        job=job,
        kind=ProducedItem.Kind.MUSIC,
        version=(last["last"] or 0) + 1,
        file=file,
        seconds=seconds,
        text=prompt,
    )


# How a product photo is labelled for a model that picks one of them.
PHOTO_LABEL = re.compile(r"Photo (\d+)")


# Which Postgres advisory lock stands for "one clean picture of the shop owner's things drawn
# at a time per ad", with the job's.
CLEAN_PICTURE_LOCK = 3


def clean_picture(scene: Scene, row: ReferencePhoto) -> str:
    """The clean picture of only `row`'s thing, drawn from the shop owner's photo once per ad
    (see _clean_picture), which joins the job's library as that photo, labelled, the first
    time it is drawn: unless it is a photo of the scene's owner part, whose picture enters
    the library as the part's own (jobs.owner_parts.draw_part_picture). Gives its key in the
    file store."""
    drawn = _clean_picture(scene, row)
    part = owner_parts.owner_part(scene)
    if part is None or not reference_photos.same_thing(row.thing, part.what):
        library_items.add_owner_photo(scene.job, row.file, drawn, f"the shop owner's {row.thing}")
    return drawn


def _clean_picture(scene: Scene, row: ReferencePhoto) -> str:
    """The clean picture of only `row`'s thing, drawn from the shop owner's photo (Julian
    2026-10-15 17:43) once per ad, by whichever step needs it first, and kept on every scene's
    row of the same photo and thing. It is a cut-out (jobs.cut_out), checked beside the photo
    by `owner_photo_check`, and drawn again when the check fails, at most
    checked_pictures.MOST_REDRAWS times
    (D8). Gives its key in the file store. Raises ReferencePhotoUnusable when it still fails,
    or the picture model refuses the photo past its retry: nothing more is made for the
    scene, and the shop owner is asked for another photo.

    Run again, as after a worker stopped, it pays for nothing already paid for: each picture
    drawn is reused in turn, and each check answered from its record."""
    if row.drawn:
        return row.drawn
    job = scene.job
    with _one_job_at_a_time(CLEAN_PICTURE_LOCK, job):
        same = ReferencePhoto.objects.filter(scene__job=job, file=row.file, thing__iexact=row.thing)
        drawn = same.exclude(drawn="").values_list("drawn", flat=True).first()
        if drawn:
            row.drawn = drawn
            return drawn
        try:
            file = cut_out.redraw_with_check(
                job,
                purpose="make_reference_photo_picture",
                prompt=reference_photos.clean_picture_prompt(row.thing),
                photo=row.file,
                check=owner_photo_check(
                    job,
                    row.file,
                    keep=f"the shop owner's {row.thing}",
                    named=f"the clean picture of the shop owner's {row.thing}",
                    photo_named=f"the shop owner's photo of their {row.thing}",
                ),
                unchecked_passes=True,
            )
        except cut_out.CutOutFailed as failed:
            if failed.refused is not None:
                raise ReferencePhotoUnusable(
                    f"the picture model refused to draw the {row.thing} from the shop owner's "
                    f"photo ({failed.refused}), so nothing more was made for scene "
                    f"{scene.number}. Ask them for another photo of the {row.thing}.",
                    thing=row.thing,
                ) from failed
            raise ReferencePhotoUnusable(
                f"the clean copy of the {row.thing} drawn from the shop owner's photo failed "
                f"all {len(failed.problems)} tries ({' '.join(failed.problems)}), so nothing "
                f"more was made for scene {scene.number}. Ask them for another photo of the "
                f"{row.thing}, showing it clearly.",
                thing=row.thing,
            ) from failed
        same.update(drawn=file)
        row.drawn = file
        return file


def owner_photo_check(
    job: Job, photo: str, *, keep: str, named: str, photo_named: str
) -> cut_out.Check:
    """How a clean picture of only `keep`, named `named`, drawn from the shop owner's photo
    at `photo` (named `photo_named`) is checked: by the cut-out check, asked once, as the
    product-only versions of library photos are (spec #210 point 6). NOT APPROVED YET
    (audit item 24: never asked; before, it was the starting picture's 3-ask vote, which
    `judge_starting_picture` still holds). Unchecked when QUALITY_CHECKS is off. A cut-out the
    check's filter refuses to look at, or that gives no answer, is kept unchecked, recorded in
    red."""

    def check(file: str) -> cut_out.Said:
        if not settings.QUALITY_CHECKS:
            return None
        said = cut_out.check_cut_out(
            job,
            file,
            photo,
            keep=keep,
            named=named,
            photo_named=photo_named,
            needs_photo=False,
        )
        if isinstance(said, cut_out.Unchecked) and said.refused:
            post_refused_by_the_filter(job, named, "it is kept unchecked")
        elif isinstance(said, cut_out.Unchecked):
            # Kept unchecked all the same: never silently (the wording is Claude's, not
            # approved yet).
            post_notice(
                job,
                notices.OWNER_PHOTO_UNCHECKED,
                f"Checking {named} gave no answer ({said.why}), so it is kept unchecked.",
                Message.Level.PROBLEM,
            )
        return said

    return check


# Which Postgres advisory locks stand for "one before-picture per ad": this number with the
# job's. Any number will do, as long as nothing else takes the same one.
BEFORE_PICTURE_LOCK = 2


def _before_picture(step: SceneStep) -> ProducedItem:
    """The ad's before-picture: the place every B-roll scene happens in, with each thing the
    scenes act on and every problem any of them shows, as it is before any starts, and no
    product or person. Every B-roll starting picture is drawn from it, so the scenes match:
    drawn alone, each got its own toilet and its own stains (round 3 #8 s3 FAIL,
    research/scenes-match/README.md).

    Drawn once per ad, by the first B-roll starting picture that needs it, from the plan's
    B-roll scenes as they stand then. Starting pictures made at the same time wait for it,
    and every one made later uses it too, so they all match. Run again, as after a worker
    stopped, it pays for nothing already paid for."""
    job = step.scene.job
    with _one_job_at_a_time(BEFORE_PICTURE_LOCK, job):
        made = latest(job, ProducedItem.Kind.BEFORE_PICTURE)
        if made is not None:
            return made
        with step_lines.showing(job, step_lines.MAKING_PLACE, scene_step=step):
            plan = call_model(
                job=job,
                purpose="plan_before_picture",
                instructions=BEFORE_PICTURE_INSTRUCTIONS,
                handoff=BeforePictureHandoff(
                    script=list(job.scenes.values_list("line", flat=True)),
                    broll_scenes=[
                        BrollSceneToDraw(
                            scene=scene.number,
                            line=scene.line,
                            shows=scene.shows,
                            broll_kind=scene.broll_kind,
                            usage=scene.usage,
                            result=scene.result,
                        )
                        for scene in job.scenes.exclude(broll_kind="")
                    ],
                    conversation=_conversation(job, until=step.started_at),
                ),
                output=BeforePicturePlan,
                pay_once=True,
            )
            sent_prompt = with_ad_look(job, plan.prompt)
            paid_for = (
                _paid_calls(job, "make_before_picture")
                .filter(handoff={"prompt": sent_prompt})
                .last()
            )
            file = (
                paid_for.output["file"]
                if paid_for is not None and paid_for.output is not None
                else draw_picture(job=job, purpose="make_before_picture", prompt=sent_prompt)
            )
            return ProducedItem.objects.create(
                job=job, kind=ProducedItem.Kind.BEFORE_PICTURE, file=file, text=plan.prompt
            )


# Which Postgres advisory lock stands for "one person-in-room picture and one room alone per
# ad", with the job's.
PERSON_AND_ROOM_LOCK = 4


def person_and_room(step: SceneStep, person_shown: str) -> tuple[ProducedItem | None, ProducedItem]:
    """The ad's person-in-room picture and its room alone (spec #210 point 12, spec #401): the
    person-in-room picture is the presenter in the before-picture's room, relaxed, nothing
    else happening, for the scenes they are seen in; the room alone is that room with nothing
    of any scene in it, for the scenes nobody is seen in (spec 2 item 53).

    The presenter in the room is drawn first, in one go, from the portrait as the face
    reference and words for them and the room (PERSON_IN_ROOM_PROMPT), once per portrait (a
    remade person is drawn there again); no step merges a finished portrait with a finished
    room, which made her look pasted on. The room alone is then drawn once per ad as an edit
    of it with her taken out (ROOM_FROM_PERSON_PROMPT), so B-roll happens in her room. An ad
    with no portrait yet has no person-in-room picture (None), which only a clip showing the
    presenter misses, and its room alone is drawn from the before-picture
    (ROOM_ALONE_PROMPT). Each is shown in the chat once.

    A clip of `step` showing the presenter (`person_shown`) in a place of its own also has
    them drawn there, when they aren't yet (`presenter_in_place`). Gives back the ad's
    person-in-room picture, then its room alone; PlaceNotDrawn when one can't be drawn.

    Run again, as after a worker stopped, it pays for nothing already paid for."""
    job = step.scene.job
    before = _before_picture(step)
    with _one_job_at_a_time(PERSON_AND_ROOM_LOCK, job):
        portrait = (
            latest(job, ProducedItem.Kind.PORTRAIT)
            if step.scene.saved_person_in_shot is not False
            else None
        )
        if portrait is None:
            if person_shown == Scene.PersonShown.HAS_FACE:
                # Nobody to draw in it: said in red, and the clip is sent no such picture.
                raise PlaceNotDrawn(ProducedItem.Kind.PERSON_IN_ROOM)
            room = latest(job, ProducedItem.Kind.ROOM_ALONE) or _draw_once(
                step, ProducedItem.Kind.ROOM_ALONE, "make_room_alone", ROOM_ALONE_PROMPT, before
            )
            show_once(job, [room])
            return None, room
        person = ad_place(job, "person_in_room") or _draw_once(
            step,
            ProducedItem.Kind.PERSON_IN_ROOM,
            "make_person_in_room",
            _person_in_room_prompt(job, AD_ROOM_WORDS.format(before=before.text)),
            before,
            portrait=portrait,
        )
        room = latest(job, ProducedItem.Kind.ROOM_ALONE) or _draw_once(
            step, ProducedItem.Kind.ROOM_ALONE, "make_room_alone", ROOM_FROM_PERSON_PROMPT, person
        )
        show_once(job, [person, room])
        scene = Scene.objects.get(pk=step.scene_id)
        if (
            scene.place is not None
            and person_shown == Scene.PersonShown.HAS_FACE
            and own_place(scene, "person_in_room") is None
        ):
            try:
                with step_lines.showing(job, step_lines.MAKING_PLACE, scene_step=step):
                    presenter_in_place(scene)
            except Exception as error:
                raise PlaceNotDrawn(ProducedItem.Kind.SCENE_PERSON_IN_ROOM) from error
    return person, room


def _person_in_room_prompt(job: Job, room: str) -> str:
    """PERSON_IN_ROOM_PROMPT for the job's presenter, in the room the words `room` describe."""
    return PERSON_IN_ROOM_PROMPT.format(who=_who_the_person_is(job).strip(), room=room.strip())


def draw_the_place(step: SceneStep, person_shown: str) -> None:
    """Draw the ad's pictures of its place, and the presenter in the scene's own place, when
    they aren't drawn yet (`person_and_room`), for a clip of `step` showing `person_shown`:
    so the picture of its place every send of a B-roll clip takes (cut-and-send's tier 3)
    is there before any of its sends is built. One that can't be drawn is said
    (`say_the_place_wasnt_drawn`), and the clip goes without it; the next clip draws it again.

    Run again, as after a worker stopped, it pays for nothing already paid for."""
    try:
        person_and_room(step, person_shown)
    except PlaceNotDrawn as not_drawn:
        say_the_place_wasnt_drawn(step, not_drawn)


# The ad's picture of its place, and one scene's own, by which drawn picture it is.
_AD_PLACE: dict[Drawn, ProducedItem.Kind] = {
    "person_in_room": ProducedItem.Kind.PERSON_IN_ROOM,
    "room": ProducedItem.Kind.ROOM_ALONE,
}
_SCENE_PLACE: dict[Drawn, ProducedItem.Kind] = {
    "person_in_room": ProducedItem.Kind.SCENE_PERSON_IN_ROOM,
    "room": ProducedItem.Kind.SCENE_ROOM,
}
_ROOMS = (ProducedItem.Kind.ROOM_ALONE, ProducedItem.Kind.SCENE_ROOM)


def person_shown_for(kind: str, asked: str = "") -> Scene.PersonShown:
    """Read the explicit presenter choice of a legacy scene. Talking implies a presenter."""
    if kind == Scene.Kind.TALKING or asked == Scene.PersonShown.HAS_FACE:
        return Scene.PersonShown.HAS_FACE
    return Scene.PersonShown.NO_FACE


def person_shown_in(scene: Scene) -> Scene.PersonShown:
    """Whether to send the saved person's reference, including for older plans."""
    if scene.saved_person_in_shot is None:
        return person_shown_for(scene.kind, scene.person_shown)
    return Scene.PersonShown.HAS_FACE if scene.saved_person_in_shot else Scene.PersonShown.NO_FACE


def drawn_for(person_shown: str) -> Drawn:
    """Which drawn picture a scene is sent (spec #210 point 12): the presenter in the room
    when they are seen, the room alone when nobody is."""
    return "person_in_room" if person_shown == Scene.PersonShown.HAS_FACE else "room"


def scene_place(scene: Scene, person_shown: str) -> tuple[Drawn, ProducedItem | None]:
    """The drawn picture (tier 3) a clip of `scene` showing `person_shown` is sent: of the
    scene's own place when it has one (Scene.place: set_place's or the fixing agent's
    place_edit's), else of the ad's; the presenter in it drawn from the portrait as it
    stands. None when that picture isn't drawn yet: never the picture of another place or
    of the person as they were."""
    person_shown = person_shown_in(scene)
    drawn = drawn_for(person_shown)
    return drawn, place_of(scene, drawn)


def talking_portrait_and_room(scene: Scene) -> tuple[ProducedItem, ProducedItem] | None:
    """The presenter's portrait and the room alone a talking scene's starting picture is drawn
    from, in place of its picture of her in the room, whose camera the picture model copies
    into every talking scene; the camera setup comes from the words instead (Julian, Nov 9
    2026, thread "Test talking scene camera angles"). None for a B-roll scene, while either
    isn't drawn, or when the scene's own place is an edited picture of her that no room alone
    shows: then that picture is used, so the edit isn't lost."""
    if scene.kind != Scene.Kind.TALKING:
        return None
    portrait = latest(scene.job, ProducedItem.Kind.PORTRAIT)
    room = place_of(scene, "room")
    if portrait is None or room is None:
        return None
    if scene.place_id is not None and not _room_shows_place(room, newest_own_place(scene)):
        return None
    return portrait, room


def _room_shows_place(room: ProducedItem, place: ProducedItem | None) -> bool:
    """Whether the room alone shows the scene's own place as it stands: it is that picture,
    or one of the two was drawn from the other."""
    return (
        place is None or room.pk in (place.pk, place.made_from_id) or room.made_from_id == place.pk
    )


def place_inputs_now(scene: Scene) -> list[list[str]]:
    """Each set of place pictures a current starting picture of the scene may have been drawn
    from, by file: its shared picture (`scene_place`), and for her talking her portrait and
    the room alone (`talking_portrait_and_room`). A picture drawn from either can be filmed."""
    _, shared = scene_place(scene, scene.person_shown)
    talking = talking_portrait_and_room(scene)
    return [
        *([[shared.file]] if shared is not None else []),
        *([[item.file for item in talking]] if talking is not None else []),
    ]


def place_of(scene: Scene, drawn: Drawn) -> ProducedItem | None:
    """The scene's `drawn` picture of its place as it stands (`scene_place`), if drawn."""
    if scene.place_id is not None:
        return own_place(scene, drawn)
    return ad_place(scene.job, drawn)


def ad_place(job: Job, drawn: Drawn) -> ProducedItem | None:
    """The ad's room alone, or its picture of the presenter as they stand in it, if drawn."""
    if drawn == "room":
        return latest(job, ProducedItem.Kind.ROOM_ALONE)
    portrait = latest(job, ProducedItem.Kind.PORTRAIT)
    if portrait is None:
        return None
    return (
        job.produced.filter(kind=ProducedItem.Kind.PERSON_IN_ROOM, person=portrait)
        .order_by("id")
        .last()
    )


def newest_own_place(scene: Scene) -> ProducedItem | None:
    """The scene's own place (Scene.place): the newest picture set_place or place_edit made
    for it, of either kind."""
    return Scene.with_removed.get(pk=scene.pk).place


def own_place(scene: Scene, drawn: Drawn) -> ProducedItem | None:
    """The scene's `drawn` picture of its own place: for the room, the room it is or the room
    its presenter picture was drawn or edited in (the ad's room alone for an edit of the ad's
    presenter picture); for the presenter, the picture it is while drawn from the portrait as
    it stands, else the presenter drawn again in its room for that portrait
    (`presenter_in_place`). None when the scene has no place of its own, or that picture
    isn't drawn."""
    place = newest_own_place(scene)
    if place is None:
        return None
    if drawn == "room":
        # An edit of the ad's presenter picture is in the ad's room.
        return _room_of(place)
    portrait = latest(scene.job, ProducedItem.Kind.PORTRAIT)
    if portrait is None:
        return None
    if place.kind == ProducedItem.Kind.SCENE_PERSON_IN_ROOM and place.person_id == portrait.pk:
        return place
    return (
        scene.produced.filter(
            kind=ProducedItem.Kind.SCENE_PERSON_IN_ROOM,
            person=portrait,
            made_from=_room_of(place),
            pk__gt=place.pk,
        )
        .order_by("id")
        .last()
    )


def _room_of(place: ProducedItem) -> ProducedItem | None:
    """The room a picture of a place shows: itself for a room, else the room the presenter
    picture it was made from, or edited from, was drawn in, or, for a presenter picture drawn
    from words (spec #401), the room taken out of it; for the ad's presenter picture drawn
    again after a remake, the ad's room alone."""
    found: ProducedItem | None = place
    made: list[ProducedItem] = []
    while found is not None and found.kind not in _ROOMS:
        made.append(found)
        found = found.made_from
    if found is not None:
        return found
    taken_out = (
        ProducedItem.objects.filter(kind__in=_ROOMS, made_from__in=made).order_by("id").last()
    )
    if taken_out is not None:
        return taken_out
    # The ad's presenter picture drawn again for a remade person, or an edit of it: the ad's
    # room alone is drawn once per ad, from the first (docs/limitations.md).
    if any(each.kind == ProducedItem.Kind.PERSON_IN_ROOM for each in made):
        return latest(place.job, ProducedItem.Kind.ROOM_ALONE)
    return None


# The separators in presenter-in-room text already saved by the older prompt.
_LEGACY_PERSON_IN_ROOM_TEXT = (
    "An upright 9:16 photo of a real, everyday customer: {presenter} Whatever setting that names, "
    "draw them in the room below, in the clothes it describes. The room: {room} It is a "
    "lived-in room, {style}"
)


def _place_words(place: ProducedItem) -> str:
    """The words a picture of a place shows the room by, for drawing the presenter in it
    again (`presenter_in_place`): the words its room was first drawn from (the before-
    picture's for the ad's, a new place's for a scene's own), then each change made to it
    since, in order. Pictures taken from another (a room taken out of a presenter picture,
    or one drawn before spec #401 by merging two pictures) add nothing."""
    changes: list[str] = []
    found: ProducedItem | None = place
    while found is not None:
        if found.kind == ProducedItem.Kind.BEFORE_PICTURE:
            words = AD_ROOM_WORDS.format(before=found.text)
            break
        filled = (
            _filled_in(PERSON_IN_ROOM_PROMPT, found.text)
            or _filled_in(_LEGACY_PERSON_IN_ROOM_TEXT, found.text)
            or _filled_in(SCENE_NEW_PLACE_PROMPT, found.text)
            or _filled_in(SCENE_PLACE_EDIT_PROMPT, found.text)
            or {}
        )
        if "edit" in filled:
            changes.append(filled["edit"])
        elif "room" in filled or "place" in filled:
            words = filled["room"] if "room" in filled else filled["place"]
            break
        found = found.made_from
    else:
        raise ValueError(f"no words say which room picture {place.pk} shows")
    if not changes:
        return words
    return CHANGED_PLACE_WORDS.format(place=words, changes=" ".join(reversed(changes)))


def _filled_in(template: str, text: str) -> dict[str, str] | None:
    """What was put into each {field} of `template` to make `text`, or None when `text`
    wasn't made from it."""
    parts = re.split(r"\{(\w+)\}", template)
    pattern = "".join(
        re.escape(part) if index % 2 == 0 else f"(?P<{part}>.*)" for index, part in enumerate(parts)
    )
    found = re.fullmatch(pattern, text, re.DOTALL)
    return found.groupdict() if found else None


class NoPlaceYet(Exception):
    """A scene's place can't be edited: the ad has no such picture yet."""


class NoPresenterYet(Exception):
    """The presenter can't be drawn in a scene's new place: the ad has no portrait yet."""


def edit_scene_place(scene: Scene, drawn: Drawn, edit: str) -> ProducedItem:
    """`scene`'s own `drawn` picture, made by the picture model from the one the scene has
    now (`place_of`: its own, else the ad's; the presenter drawn in its own place first when
    they aren't yet) with the small change `edit`, as SCENE_PLACE_EDIT_PROMPT orders: for
    that scene only, and its place from now on (Scene.place). NoPlaceYet when there is
    nothing to edit. Run again, as after a worker stopped, it pays for nothing already paid
    for."""
    with step_lines.showing(scene.job, step_lines.MAKING_PLACE, scene=scene):
        base = place_of(scene, drawn)
        if base is None and drawn == "person_in_room" and scene.place_id is not None:
            base = presenter_in_place(scene)
        if base is None:
            raise NoPlaceYet(drawn)
        prompt = SCENE_PLACE_EDIT_PROMPT.format(edit=edit.strip())
        file = _edited_once(scene.job, "edit_scene_place", prompt, [base.file])
        made = _kept_place(
            scene, _SCENE_PLACE[drawn], file, made_from=base, prompt=prompt, person=base.person
        )
        _set_place(scene, made)
        return made


def new_scene_place(scene: Scene, drawn: Drawn, place: str) -> list[ProducedItem]:
    """`scene`'s own place, drawn fresh from the description `place`: for that scene only,
    and its place from now on (Scene.place). A room alone is drawn from the words
    (SCENE_NEW_PLACE_PROMPT); a person-in-room picture is drawn as the ad's is (spec #401):
    the presenter in that place first, in one go from the portrait and words
    (PERSON_IN_ROOM_PROMPT), then the scene's room alone as an edit of it with her taken out
    (ROOM_FROM_PERSON_PROMPT). Gives back what was made, the picture asked for last. Run
    again, it pays for nothing already paid for."""
    job = scene.job
    portrait = latest(job, ProducedItem.Kind.PORTRAIT)
    if drawn == "person_in_room" and portrait is None:
        raise NoPresenterYet()
    with step_lines.showing(job, step_lines.MAKING_PLACE, scene=scene):
        if drawn == "person_in_room":
            assert portrait is not None
            person = _presenter_drawn(scene, portrait, place, made_from=None)
            file = _edited_once(job, "make_scene_room", ROOM_FROM_PERSON_PROMPT, [person.file])
            room = _kept_place(
                scene,
                ProducedItem.Kind.SCENE_ROOM,
                file,
                made_from=person,
                prompt=ROOM_FROM_PERSON_PROMPT,
            )
            _set_place(scene, person)
            return [room, person]
        prompt = SCENE_NEW_PLACE_PROMPT.format(place=place.strip())
        sent_prompt = with_ad_look(job, prompt)
        paid_for = (
            _paid_calls(job, "draw_scene_room").filter(handoff={"prompt": sent_prompt}).last()
        )
        file = (
            paid_for.output["file"]
            if paid_for is not None and paid_for.output is not None
            else draw_picture(job=job, purpose="draw_scene_room", prompt=sent_prompt)
        )
        room = _kept_place(scene, ProducedItem.Kind.SCENE_ROOM, file, made_from=None, prompt=prompt)
        _set_place(scene, room)
        return [room]


def presenter_in_place(scene: Scene) -> ProducedItem:
    """The presenter, from the portrait as it stands, drawn again in the scene's own place as
    the ad's is drawn (spec #401): in one go from the portrait and the words of that place
    (`_place_words`), never by merging the portrait with its picture. For a scene whose place
    is a room alone, or whose presenter picture shows the person as they were. Kept as made
    from the place's room, so `own_place` finds it. The scene's place stays as it is: the
    picture is of it. NoPresenterYet before the person is made. Run again, it pays for
    nothing already paid for."""
    job = scene.job
    portrait = latest(job, ProducedItem.Kind.PORTRAIT)
    if portrait is None:
        raise NoPresenterYet()
    place = newest_own_place(scene)
    assert place is not None, "only a scene with its own place has the presenter drawn in it"
    room = _room_of(place)
    assert room is not None, "every picture of a place shows a room"
    return _presenter_drawn(scene, portrait, _place_words(place), made_from=room)


def _presenter_drawn(
    scene: Scene, portrait: ProducedItem, room: str, *, made_from: ProducedItem | None
) -> ProducedItem:
    """The presenter in `scene`'s own place, the room the words `room` describe, drawn in one
    go from `portrait` (PERSON_IN_ROOM_PROMPT) and kept as the scene's."""
    prompt = _person_in_room_prompt(scene.job, room)
    file = _edited_once(scene.job, "make_scene_person_in_room", prompt, [portrait.file])
    return _kept_place(
        scene,
        ProducedItem.Kind.SCENE_PERSON_IN_ROOM,
        file,
        made_from=made_from,
        prompt=prompt,
        person=portrait,
    )


def _set_place(scene: Scene, place: ProducedItem) -> None:
    """Make `place` the scene's own place, saved at once."""
    Scene.with_removed.filter(pk=scene.pk).update(place=place)
    scene.place = place


def _edited_once(job: Job, purpose: str, prompt: str, pictures: list[str]) -> str:
    """The picture model's picture made from `pictures` as `prompt` says, unless it was made
    before the worker stopped."""
    sent_prompt = with_ad_look(job, prompt)
    paid_for = (
        _paid_calls(job, purpose)
        .filter(handoff={"prompt": sent_prompt, "pictures": pictures})
        .last()
    )
    if paid_for is not None and paid_for.output is not None:
        file: str = paid_for.output["file"]
        return file
    return edit_picture(job=job, purpose=purpose, prompt=sent_prompt, pictures=pictures)


def _kept_place(
    scene: Scene,
    kind: ProducedItem.Kind,
    file: str,
    *,
    made_from: ProducedItem | None,
    prompt: str,
    person: ProducedItem | None = None,
) -> ProducedItem:
    """The scene's next version of `kind`, the picture `file`; the same one when it was kept
    before the worker stopped, so the newest stays the scene's."""
    newest = scene.produced.filter(kind=kind).order_by("version").last()
    if (
        newest is not None
        and newest.file == file
        and newest.person_id == (person.pk if person is not None else None)
    ):
        return newest
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        kind=kind,
        version=(newest.version + 1) if newest is not None else 1,
        file=file,
        made_from=made_from,
        person=person,
        text=prompt,
    )


# What the shop owner is told each of the ad's pictures of its place is, when it can't be drawn.
PLACE_PICTURE_NAMES = {
    ProducedItem.Kind.ROOM_ALONE: "picture of the ad's place on its own",
    ProducedItem.Kind.PERSON_IN_ROOM: "picture of the presenter in the ad's place",
    ProducedItem.Kind.SCENE_PERSON_IN_ROOM: "picture of the presenter in a scene's own place",
}


class PlaceNotDrawn(Exception):
    """The picture model couldn't draw the ad's room alone or its person-in-room picture."""

    def __init__(self, kind: ProducedItem.Kind) -> None:
        super().__init__(f"the {PLACE_PICTURE_NAMES[kind]} couldn't be drawn")
        self.kind = kind


def say_the_place_wasnt_drawn(step: SceneStep, failed: PlaceNotDrawn) -> None:
    """Record, in red, that one of the ad's pictures of its place, or the presenter in a
    scene's own place, couldn't be drawn for the clip of `step`, once per scene and picture:
    a clip it was for is sent no picture of its place, and the next B-roll clip draws it
    again."""
    job = step.scene.job
    logger.error("Job %s: %s", job.pk, failed, exc_info=failed.__cause__)
    text = (
        f"The {PLACE_PICTURE_NAMES[failed.kind]} couldn't be drawn for scene "
        f"{step.scene.number}'s clip, so the ad doesn't have it yet. It is drawn again when the "
        "next scene showing the product gets its clip."
    )
    # A scene's clip sent again, as after a worker stopped, tells nothing twice.
    job.refresh_from_db(fields=["ad_warnings", "product"])
    if all(warning["text"] != text for warning in warnings_for_ad(job)):
        post_notice(
            job, notices.PLACE_NOT_DRAWN, text, Message.Level.PROBLEM, scene=step.scene.number
        )


def _draw_once(
    step: SceneStep,
    kind: ProducedItem.Kind,
    purpose: str,
    prompt: str,
    made_from: ProducedItem,
    *,
    portrait: ProducedItem | None = None,
) -> ProducedItem:
    """Have the picture model draw `kind` as `prompt` orders, from the portrait alone when
    given (the presenter in a place, drawn in one go from words), else as an edit of
    `made_from`, unless it was drawn before the worker stopped, and keep it."""
    job = step.scene.job
    pictures = [portrait.file] if portrait else [made_from.file]
    sent_prompt = with_ad_look(job, prompt)
    paid_for = _paid_calls(job, purpose).filter(
        handoff={"prompt": sent_prompt, "pictures": pictures}
    )
    drawn = paid_for.last()
    if drawn is not None and drawn.output is not None:
        file = drawn.output["file"]
    else:
        with step_lines.showing(job, step_lines.MAKING_PLACE, scene_step=step):
            file = _drawn(kind, purpose, sent_prompt, pictures, job)
    newest = latest(job, kind)
    return ProducedItem.objects.create(
        job=job,
        kind=kind,
        version=newest.version + 1 if newest is not None else 1,
        file=file,
        made_from=made_from,
        person=portrait,
        text=prompt,
    )


def _drawn(
    kind: ProducedItem.Kind, purpose: str, prompt: str, pictures: list[str], job: Job
) -> str:
    """Have the picture model draw `kind`: PlaceNotDrawn, from what went wrong, if it can't."""
    try:
        return edit_picture(job=job, purpose=purpose, prompt=prompt, pictures=pictures)
    except Exception as error:
        raise PlaceNotDrawn(kind) from error


def show_once(job: Job, made: list[ProducedItem]) -> None:
    """Show the chat each of `made` it wasn't shown yet, as the portrait is shown."""
    if job.session is None:
        return
    unseen = [
        item
        for item in made
        if not Attachment.objects.filter(message__session=job.session, file=item.file).exists()
    ]
    if unseen:
        messages.add(
            job.session,
            role=Message.Role.AGENT,
            ad=job.number,
            carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, item.file) for item in unseen],
        )


def judge_starting_picture(
    job: Job | None,
    picture: str,
    photo: str,
    *,
    about: str,
    named: str = "",
    photo_named: str = "the shop photo",
    owner_part: owner_parts.OwnerPart | None = None,
) -> list[str]:
    """What is wrong with the starting picture at `picture`, from a judge shown the picture,
    then the shop photo at `photo` it was drawn from, for how the product is built: each
    problem its failing answers found, when FAILS_TO_FAIL of its ASKS answers
    fail it; nothing when it passes. An ask the safety filter blocks, or whose answer can't
    be had, counts as not checked: the picture is paid for, and failing it would pay for it
    again. `about` names the picture in the log. A picture that draws `owner_part` from its
    sentence is checked with the sentence for that part, as no photo shows it.

    A shop photo the safety filter refuses is left out, and the picture judged without it;
    the chat is told in red, naming the picture as `named` does (its starting picture, by
    `about`, unless told) and the photo as `photo_named` does. A job of None, as in an eval,
    has no chat."""
    named = named or f"{about}'s starting picture"
    shop_photo = Image(label="The shop photo:", key=photo)
    passes = 0
    problems: list[str] = []
    left_out: list[Image] = []
    refused = False
    # Asked until the answers settle it, so a picture two answers pass isn't asked a third.
    for ask in range(1, ASKS + 1):
        if passes > ASKS - FAILS_TO_FAIL or len(problems) >= FAILS_TO_FAIL:
            break
        try:
            # The shop photo the safety filter refuses is left out, and the picture judged
            # without it (requirement 22); the picture judged never is.
            handoff = owner_parts.check_handoff(ask, owner_part)
            verdict, left = past_the_safety_filter(
                lambda shown: call_model(
                    job=job,
                    purpose="check_starting_picture",
                    instructions=(
                        STARTING_PICTURE_CHECK
                        if owner_part is None
                        else f"{STARTING_PICTURE_CHECK}\n\n{owner_parts.CHECK_RULE}"
                    ),
                    handoff=handoff,  # noqa: B023 (asked before the next loop)
                    output=StartingPictureVerdict,
                    images=shown,
                    pay_once=True,
                ),
                [Image(label="The picture to judge:", key=picture), shop_photo],
                may_leave_out=lambda image: image == shop_photo,
            )
            left_out += left
        except (UnusableReply, OutsideServiceDown, BlockedBySafetyFilter) as error:
            logger.warning(
                "Ask %s about %s's starting picture went unchecked: %s", ask, about, error
            )
            refused = refused or isinstance(error, BlockedBySafetyFilter)
            continue
        if verdict.verdict == "pass":
            passes += 1
        else:
            assert verdict.problem is not None, "a failing answer says why"
            problems.append(verdict.problem)
    if job is not None and left_out:
        post_left_out_by_the_filter(job, [photo_named], f"{named} was checked")
    if job is not None and refused:
        unchecked = passes + len(problems) == 0
        post_refused_by_the_filter(
            job,
            named,
            "it is kept unchecked" if unchecked else "some of its checks couldn't be made",
        )
        if unchecked:
            text = f"Please look at {named} yourself: I couldn't check it."
            if all(warning["text"] != text for warning in warnings_for_ad(job)):
                post_notice(job, notices.CHECK_IT_YOURSELF, text, Message.Level.INFO)
    return problems if len(problems) >= FAILS_TO_FAIL else []


def _transcribe_clip(step: SceneStep) -> ProducedItem:
    """Write down what was heard in the audio the step was started for, word by word with
    when each was said, exactly as heard: nothing is tidied or matched to the line. Gives
    back the transcript, kept as the scene's next version.

    Run again, as after a worker stopped, it pays for nothing already paid for: a transcript
    made but not kept is kept rather than made again."""
    made = step.produced.first()
    if made is not None:
        return made
    scene = step.scene
    job = scene.job
    audio = step.made_from
    assert audio is not None, "a transcript step is started for its audio"
    paid_for = _paid_for_before(job, "transcribe_line", charged_to=step.tool_call)
    heard = (
        transcription_from(paid_for)
        if paid_for
        else transcribe(
            job=job,
            purpose="transcribe_line",
            audio_key=_clip_sound(audio.file),
        )
    )
    return ProducedItem.objects.create(
        job=job,
        scene=scene,
        step=step,
        kind=ProducedItem.Kind.TRANSCRIPT,
        version=_next_version(scene, ProducedItem.Kind.TRANSCRIPT),
        text=heard.text,
        words=transcription_output(heard)["words"],
        made_from=audio,
    )


def _clip_sound(file: str) -> str:
    """Scribe receives the clip's own sound as WAV, without changing the kept clip."""
    with tempfile.TemporaryDirectory() as folder:
        clip = Path(folder) / "clip.mp4"
        audio = Path(folder) / "sound.wav"
        clip.write_bytes(file_store.read(file))
        assembly._ffmpeg("-i", str(clip), "-vn", "-acodec", "pcm_s16le", str(audio))
        return file_store.save("clip-sound.wav", audio.read_bytes())


def transcribe_clip(step: SceneStep, clip: ProducedItem) -> ProducedItem | None:
    """Keep a clip's transcript once, including across a worker restart. A failed
    transcription is recorded and leaves the clip available without caption timings."""
    heard, _ = SceneStep.objects.get_or_create(
        scene=step.scene,
        tool_call=step.tool_call,
        kind=SceneStep.Kind.TRANSCRIPT,
        made_from=clip,
        # This child runs inside the scene agent, never as a separately dispatched step.
        defaults={"status": SceneStep.Status.FINISHED, **SceneStep.snapshot(step.scene)},
    )
    if heard.status == SceneStep.Status.FAILED:
        return None
    try:
        transcript = _transcribe_clip(heard)
    except Exception as error:
        heard.status = SceneStep.Status.FAILED
        heard.reason = str(error)[:500]
        heard.finished_at = timezone.now()
        heard.save(update_fields=["status", "reason", "finished_at"])
        notices.post_notice(
            step.scene.job,
            notices.STEP_NOT_MADE,
            f"Scene {step.scene.number}'s clip could not be transcribed: {error}",
            Message.Level.PROBLEM,
            scene=step.scene.number,
        )
        return None
    heard.status = SceneStep.Status.FINISHED
    heard.finished_at = timezone.now()
    heard.save(update_fields=["status", "finished_at"])
    return transcript


# Why a fix resumed with the shop owner's answer ended, when an error stopped the agent.
STOPPED_AFTER_THE_ANSWER = (
    "The fixing agent stopped on an error after it was carried on, so its last try stays."
)


def _kept_when_stopped(step: SceneStep, first: ProducedItem | None) -> ProducedItem:
    """The clip a B-roll clip step keeps once an error stopped the fixing agent: its first
    clip, unless the fix was carried on after it was parked, with the shop owner's answer
    or after their pause. The scene had its last try in the ad while the fix waited, so it
    keeps it, as a give-up does, and the shop owner is shown every try."""
    if not _carried_on(step):
        assert first is not None, "a step that made its own clip keeps it"
        return _first_kept(step, first)
    AgentFix.objects.filter(
        step=step, finished_at__isnull=False, passed__isnull=True, gave_up=""
    ).update(gave_up=STOPPED_AFTER_THE_ANSWER)
    kept = _ended(step).kept
    assert kept is not None, "a give-up of a step of its own keeps its last try"
    return kept


def _carried_on(step: SceneStep) -> bool:
    """Whether `step`'s fix ended and was opened again since: for a photo or video the shop
    owner answered its question with, or after their pause."""
    return AgentFix.objects.filter(step=step, resumed_at__isnull=False).exists()


def agent_fix(step: SceneStep) -> AgentFix | None:
    """How the fixing agent ended with a B-roll clip step, a try passed or it gave up, or
    None when it never took it, hasn't ended yet, or an error stopped it."""
    return (
        AgentFix.objects.filter(step=step, finished_at__isnull=False)
        .filter(Q(passed__isnull=False) | ~Q(gave_up=""))
        .select_related("passed", "kept")
        .first()
    )


def tried_at(clip: ProducedItem) -> SceneStep | None:
    """The clip step a clip is a try of: the step the fixing agent fixed, for a try it
    filmed (each try is made in a step of its own), else the clip's own step."""
    found = AgentFixTry.objects.filter(clip=clip).select_related("agent_fix__step").first()
    return found.agent_fix.step if found is not None else clip.step


def agent_gave_up(step: SceneStep) -> bool:
    """Whether the fixing agent gave up on a B-roll clip step: the shop owner is then shown
    every try, to pick from."""
    ended = agent_fix(step)
    return ended is not None and not ended.passed_id


def _ended(step: SceneStep) -> AgentFix:
    """Keep how the fixing agent ended with `step`: a try passed, or it gave up, when the
    scene keeps its last try, all at once. A give-up kept already is left as it is, so it can
    be kept again whenever it may not have been."""
    with transaction.atomic():
        Job.with_dropped.select_for_update().get(pk=step.scene.job_id)
        ended = AgentFix.objects.select_for_update().get(step=step)
        if ended.passed_id is not None or ended.said_to_camera or ended.kept_id is not None:
            return ended
        scene = Scene.objects.select_for_update().get(pk=step.scene_id)
        ended.kept = _as_the_last_try_filmed_it(scene, step)
        ended.save(update_fields=["said_to_camera", "kept", "camera_before"])
    return ended


def _as_the_last_try_filmed_it(scene: Scene, step: SceneStep) -> ProducedItem:
    """For a give-up that keeps the last try of `step`: the scene, put back by the give-up as
    it was before try 1, is as that try was filmed again, so its clip says the line and shows
    what the scene shows, as when a try passes. Gives the clip in the ad: the last try, or the
    first clip when no try was filmed. A clip made but never a try, as when the worker stopped
    while the judge watched it, is passed over, and the clip kept brought back on top of it."""
    landing = _clip_tries(step)
    if not landing:
        # A door 2 step films nothing itself: with no try filmed, its clip from before, the
        # one the shop owner noted, stays.
        noted = AgentFix.objects.get(step=step).first_clip
        assert noted is not None, "the fix started from the clip the shop owner noted"
        landing = [noted]
    kept = landing[-1]
    filmed = AgentFixTry.objects.filter(clip=kept).first()
    if filmed is not None:
        was = (scene.line, scene.shows, scene.result)
        # A give-up restores the try's creative row, while a concurrently committed
        # place/person change remains live. Explicit owner version swaps restore the
        # step snapshot too; an automatic give-up must not undo that outside change.
        for name, value in {"owner_words": [], **filmed.scene_row}.items():
            setattr(scene, name, value)
        # A try's new line, or what it shows, was fact checked before it was filmed.
        if (scene.line, scene.shows, scene.result) != was:
            scene.fact_checked = True
            scene.fact_check_input = ""
            scene.fact_problems = []
    scene.save()
    if not finish_with_clip(scene, kept) or _newest_clip(scene) == kept:
        return kept
    number = next(
        version.number for version in versions(scene, landing=landing) if version.clip == kept
    )
    return bring_back_clip(kept, back_to=number)


def _kept_a_try(step: SceneStep, ended: AgentFix) -> bool:
    """Whether a give-up on `step` kept one of its own clips in the ad, its last try or its
    first, as door 1 does, rather than the scene's clip from before a fix."""
    return ended.kept is not None and ended.kept.file in {clip.file for clip in _clip_tries(step)}


def _what_is_kept(step: SceneStep) -> str:
    """The clip of `step` a give-up that kept one of its own has in the ad, as named to the
    shop owner and the producer."""
    # A door 2 step films nothing itself: every clip of its own is a try.
    return "the last try" if step.fixes_a_note or len(_clip_tries(step)) > 1 else "the first clip"


# Why the fixing agent gave up on a scene whose step the worker stopped in the middle of.
STOPPED_BY_A_RESTART = "The worker restarted while the fixing agent worked on the scene."


def end_the_agents_fixing(step: SceneStep) -> None:
    """For a clip step failed as the worker restarted in the middle of it: end the fixing
    agent's work on it, if it took it, so no try the judge failed is in the ad. A fixing
    still going is given up, its scene put back as it was before try 1, as no worker carries
    it on. A give-up is then kept, if it wasn't yet: the scene keeps its last try. A scene with
    no try filmed is planned again, as the step's own clip fails with it, and a question its
    fix was parked on is withdrawn."""
    from agents.scene_agent import lifecycle

    fixing = AgentFix.objects.filter(step=step).first()
    if fixing is None:
        return
    if fixing.finished_at is None:
        lifecycle.give_up(fixing, STOPPED_BY_A_RESTART)
    if agent_fix(step) is None or fixing.passed_id is not None:
        return
    ended = _ended(step)
    # The step fails, so a clip of its own is no clip of the ad's: only a try, filmed in a step
    # of its own, is. With no try filmed, the scene waits for its clip to be made again, and a
    # question the fix was parked on is withdrawn: no answer can resume a fix whose step failed.
    # A step run again to carry its fix on had its own clip in the ad already: it stays there.
    if ended.kept is not None and ended.kept.step_id == step.pk and not carries_its_fix_on(step):
        Scene.objects.get(pk=step.scene_id).plan_again()
        OwnerQuestion.objects.filter(agent_fix=ended, answered_at__isnull=True).delete()


def carries_its_fix_on(step: SceneStep) -> bool:
    """Whether `step` was run again to carry on the fix parked on it, with the shop owner's
    answer or after their pause: it had finished, its clip in the ad, so ending it partway
    must leave that clip there."""
    from jobs import owner_answers  # It imports the watcher, which imports this module.

    return (
        owner_answers.resuming(step)
        or AgentFix.objects.filter(step=step, resumed_at__isnull=False).exists()
    )


def back_to_the_clip_before(step: SceneStep) -> ProducedItem | None:
    """For a door 2 step the fixing agent stopped on before any try was carried on: the
    scene's clip from before the step is its newest again, brought back for nothing when a try
    is newer. Gives the clip in the ad now."""
    scene = Scene.objects.get(pk=step.scene_id)
    before = step.shown_before(ProducedItem.Kind.CLIP)
    made = versions(scene)
    kept = made[-1].clip if made else None
    if before is not None and kept != before:
        back_to = next((version.number for version in made if version.clip == before), None)
        kept = bring_back_clip(before, back_to=back_to)
    return kept


def _first_kept(step: SceneStep, first: ProducedItem) -> ProducedItem:
    """The first clip of a B-roll clip step kept as the scene's clip once the fixing agent
    stopped: brought back on top of any try it made."""
    if _newest_clip(step.scene) == first:
        return first
    landing = _clip_tries(step)
    number = next(
        version.number for version in versions(step.scene, landing=landing) if version.clip == first
    )
    return bring_back_clip(first, back_to=number)


def _newest_clip(scene: Scene) -> ProducedItem | None:
    return scene.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("id").last()


def _shown_again_for(scene: Scene, clip: ProducedItem) -> None:
    """Undo the say to camera of a scene the fixing agent gave up on, still said to camera,
    as one of its tries, `clip`, is gone back to: the scene shows what it showed before, as
    the try filmed it, and the scene after it follows it again. Only a give-up from before
    2026-10-23 said its scene to camera."""
    step = tried_at(clip)
    ended = agent_fix(step) if step is not None else None
    if step is None or scene.shows or ended is None or not ended.said_to_camera:
        return
    before = ended.camera_before
    filmed = AgentFixTry.objects.filter(clip=clip).first()
    row = filmed.scene_row if filmed is not None else {}
    shown = {
        "shows": row.get("shows") or before["shows"],
        **{field: before[field] for field in BROLL_FIELDS},
        **{field: row[field] for field in ("broll_kind", "person_shown", "result") if field in row},
        "shortened_from": before["shortened_from"],
        "second_state": before["second_state"],
    }
    # A line changed since the give-up is newer than the try's: it stays, and the try's
    # clip, no longer saying it, is made again from its picture.
    if row.get("line") and scene.line == step.line:
        shown["line"] = row["line"]
    Scene.objects.filter(pk=scene.pk).update(**shown)
    if before["next_second_state"] is not None:
        scene.job.scenes.filter(number=scene.number + 1).update(
            second_state=before["next_second_state"]
        )
    scene.refresh_from_db()


def clip_tries(step: SceneStep) -> list[ProducedItem]:
    """A B-roll clip step's clips made, oldest first: its first, then each try."""
    return _clip_tries(step)


def _clip_tries(step: SceneStep) -> list[ProducedItem]:
    """A B-roll clip step's clips made so far, oldest first: its first, then each try the
    fixing agent filmed (each in a step of its own). A clip brought back as the one kept
    isn't another."""
    first = step.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("id").first()
    filmed = AgentFixTry.objects.filter(agent_fix__step=step, clip__isnull=False).order_by("number")
    tries = [each.clip for each in filmed.select_related("clip") if each.clip]
    # A fix row's step (door 2) films nothing itself: its try 0 is the clip from before.
    return [first, *tries] if first is not None else tries


def _tries_shown(step: SceneStep) -> list[ProducedItem]:
    """The clips a tries notice under a B-roll clip step shows, oldest first: its clip tries,
    or, for a step from before the fixing agent, its first clip and the old auto-fix's
    remakes (#180)."""
    tries = _clip_tries(step)
    if AgentFix.objects.filter(step=step).exists():
        return tries
    return [*tries[:1], *_old_remakes(step)]


def try_name(clip: ProducedItem) -> str:
    """Which try of its step a clip is, as the shop owner is shown it: "first clip", or
    "try 1"."""
    return f"try {clip.remake}" if clip.remake else "first clip"


@dataclass(frozen=True)
class TryShown:
    """One try of a clip the judge failed every try of, as the shop owner is shown it."""

    clip: ProducedItem
    # "First clip", "Try 1".
    name: str
    # The label of the scene version it is.
    version: str
    # What the judge still sees wrong in it, in its words: its first answer's.
    problem: str


@dataclass(frozen=True)
class TriesShown:
    """Every try of a B-roll clip step the judge failed every try of, and the one in the ad
    now: the scene's current clip, when it is one of them, else None."""

    scene: int
    tries: list[TryShown]
    in_ad: ProducedItem | None
    # The try the fixing agent would pick, when it gave up and picked one.
    picked: ProducedItem | None = None
    # Why the fixing agent gave up, in its words.
    reason: str = ""
    # Whether a try can be swapped in: one is in the ad, or the scene still stands as the
    # agent's give-up left it.
    on_offer: bool = False


def tries_shown(step: SceneStep) -> TriesShown:
    """What the chat shows of a clip step the judge failed every try of, as it stands now."""
    made = versions(step.scene)
    labels = {version.clip.pk: version.label for version in made if version.clip is not None}
    tries = _tries_shown(step)
    current = made[-1].clip if made else None
    # A clip that no longer says the scene's line, changed since, isn't the ad's any more.
    scene = step.scene
    if current is not None and not says_the_line_as_it_stands(scene, current):
        current = None
    in_ad = next(
        (clip for clip in tries if current is not None and current.file == clip.file),
        None,
    )
    ended = agent_fix(step)
    return TriesShown(
        scene=step.scene.number,
        tries=[
            TryShown(
                clip=clip,
                name=try_name(clip).capitalize(),
                version=labels.get(clip.pk, ""),
                # The first only, SIDES' before MOTION's: one problem per try.
                problem=first_problem(_ruling(clip)),
            )
            for clip in tries
        ],
        in_ad=in_ad,
        picked=ended.picked_clip if ended is not None else None,
        reason=ended.gave_up if ended is not None and not ended.is_scene_agent else "",
        on_offer=in_ad is not None or _as_the_give_up_left_it(step),
    )


def first_problem(ruling: dict[str, Any]) -> str:
    """The one problem a clip the judge failed is shown with: the first it still fails on,
    SIDES' before MOTION's."""
    return next(iter(clip_judge.still_failing(ruling)), "")


def _as_the_give_up_left_it(step: SceneStep) -> bool:
    """Whether the scene of a clip step the fixing agent gave up on still stands as the
    give-up left it, so a try can be swapped in: said to camera with the line it had, or its
    clip from before still in the ad."""
    ended = agent_fix(step)
    if ended is None or ended.passed_id is not None:
        return False
    scene = step.scene
    if ended.said_to_camera:
        return not scene.shows and scene.line == step.line
    made = versions(scene)
    return (
        ended.kept is not None
        and bool(made)
        and made[-1].clip == ended.kept
        and says_the_line_as_it_stands(scene, ended.kept)
    )


def open_question(scene: Scene) -> OwnerQuestion | None:
    """The scene's open question for the shop owner: the one the fixing agent asked, with no
    answer handed in yet (spec #210 point 23). Its `question` is the agent's words, to show
    on the scene's card; its `agent_fix` the fix an answer goes to
    (`owner_answers.answer`)."""
    return (
        OwnerQuestion.objects.filter(scene=scene, answered_at__isnull=True, answer__isnull=True)
        .select_related("agent_fix", "tool_call")
        .order_by("-asked_at", "-id")
        .first()
    )


def say_the_agent_gave_up(step: SceneStep) -> None:
    """Show the shop owner every try of a B-roll clip the fixing agent gave up on, to pick
    from, by code, never silent: the judge failed each, and the scene keeps its last try, or
    the clip it had before (or, for a give-up from before 2026-10-23, is said to camera). The
    notice ends the step in the chat: nothing else shows for it. A fix parked on a question
    for the shop owner was said when it was asked (`say_the_agent_asked`)."""
    ended = agent_fix(step)
    assert ended is not None and ended.passed_id is None, "the agent gave up on the step"
    number = step.scene.number
    if ended.paused_at is not None:
        _say_the_fix_paused(step, ended)
        return
    capped = ", the most I may make," if ended.ended_by_cap else ""
    tried = len(_clip_tries(step))
    made = " and made your change" if step.fixes_a_note else ""
    found = f"None of the {tried} tries at scene {number}'s clip{capped} passed my check{made}"
    post_notice(
        step.scene.job,
        notices.TRIES_TO_PICK,
        f"{found}, so {_in_the_ad_meanwhile(step, ended)}. "
        f"Any try can be picked on scene {number}'s card.",
        Message.Level.INFO,
        step=messages.StepSignal(number, Message.StepKind.CLIP, Message.StepState.MADE),
        tries_of=step.pk,
    )


def _in_the_ad_meanwhile(step: SceneStep, ended: AgentFix) -> str:
    """What a give-up, or a fix parked on a question, left in the ad for the scene, as a
    clause for the chat: "the last try is in the ad", or the like."""
    number = step.scene.number
    if ended.kept is not None and not says_the_line_as_it_stands(step.scene, ended.kept):
        return f"scene {number} needs filming again; its old clip stays a version"
    if ended.said_to_camera:
        return f"scene {number}'s line will be said to camera instead"
    if _kept_a_try(step, ended):
        return f"{_what_is_kept(step)} is in the ad"
    if ended.kept is not None:
        return f"scene {number} keeps the clip it had before"
    return "the last try is in the ad"


def _say_the_fix_paused(step: SceneStep, ended: AgentFix) -> None:
    """The line for a fix the shop owner's pause parked between tries (the wording is
    Claude's, not approved yet): what is in the ad while it waits."""
    number = step.scene.number
    post_notice(
        step.scene.job,
        notices.REPLY,
        f"Scene {number}'s fix stopped between tries for your pause, so "
        f"{_in_the_ad_meanwhile(step, ended)} meanwhile.",
        Message.Level.INFO,
        step=messages.StepSignal(number, Message.StepKind.CLIP, Message.StepState.MADE),
    )


# What swapping in a try is told when its tries aren't on offer any more: the scene has a
# newer clip, or its line changed since.
TRIES_NOT_ON_OFFER = "Those tries aren't on offer any more."
TRY_IN_THE_AD = "That try is already in the ad."


class TryNotOnOffer(Exception):
    """Swapping in a try that can't be swapped in, saying why."""


def _try_to_use(clip: ProducedItem) -> int:
    """The number of the scene version a try of a clip the judge failed every try of is, to
    swap it in for nothing: it must be one of the tries the chat showed, those tries still
    hold the clip in the ad, or the scene stands as the fixing agent's give-up left it, and
    it isn't the one in the ad. Refuses, saying why, otherwise, and while the scene's picture
    or clip is being made."""
    step = tried_at(clip)
    scene = clip.scene
    if (
        step is None
        or scene is None
        or step.kind != SceneStep.Kind.CLIP
        or not step.tries_shown.exists()
        or clip not in _tries_shown(step)
    ):
        raise TryNotOnOffer(TRIES_NOT_ON_OFFER)
    shown = tries_shown(step)
    if shown.in_ad == clip:
        raise TryNotOnOffer(TRY_IN_THE_AD)
    if scene.steps.filter(
        kind__in=[
            SceneStep.Kind.STARTING_PICTURE,
            SceneStep.Kind.DRAW_SCENE_PICTURE,
            SceneStep.Kind.END_SCENE_PICTURE,
            SceneStep.Kind.CLIP,
            SceneStep.Kind.FILM_SCENE,
            HISTORICAL_SCENE_WORK,
        ],
        status=SceneStep.Status.RUNNING,
    ).exists():
        raise TryNotOnOffer(
            f"Scene {scene.number}'s picture or clip is being made right now. Tap again once "
            "it's ready."
        )
    number = next(version.number for version in versions(scene) if version.clip == clip)
    if not go_back_is_free(scene, number):
        version = versions(scene)[number - 1]
        raise TryNotOnOffer(version_refilm_offer(scene, version))
    return number


def is_a_try_on_offer(clip: ProducedItem) -> bool:
    """Whether `clip` is a try of a clip the judge failed every try of that can be swapped in
    now."""
    try:
        _try_to_use(clip)
    except TryNotOnOffer:
        return False
    return True


def use_try(clip: ProducedItem, *, show: bool = True) -> GoneBack:
    """Swap a try of a clip the judge failed every try of into the ad, as the shop owner
    tapped: its version is gone back to, for nothing, with nothing made, judged or paid for,
    and the chat is shown it, a scene said to camera when the fixing agent gave up showing
    what the try was made for again. The tap is their yes. Refuses, saying why, unless
    `is_a_try_on_offer`.
    Not to `show` it leaves the chat as it was, as go_back."""
    assert clip.scene is not None, "a try is a scene's clip"
    return go_back(clip.scene, _try_to_use(clip), show=show)


def kept_before_it_failed(scene: Scene) -> ProducedItem | None:
    """The clip the scene's newest clip step kept before it failed, as when the worker stopped
    while the judge looked at it or an error came after (spec #247 point 8): the scene isn't
    finished with it, but it can be kept rather than made again. None when that step didn't
    fail, kept no clip, or the fixing agent took it (its tries are picked from instead)."""
    step = scene.steps.filter(kind=SceneStep.Kind.CLIP).order_by("id").last()
    if (
        step is None
        or step.status != SceneStep.Status.FAILED
        or AgentFix.objects.filter(step=step).exists()
    ):
        return None
    return step.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("id").first()


def keep_the_clip_before_it_failed(clip: ProducedItem) -> None:
    """Keep the clip a failed clip step made (`kept_before_it_failed`) as the scene's clip: its
    step counts as finished, so the clip is a version of the scene like any other, and the
    scene is finished; the chat is shown it. Nothing is made, judged or paid for. Raises
    SceneBusy while the scene's picture or clip is being made, and NoSuchVersion when the
    scene changed since the clip was made for it."""
    from . import stale  # It reads scenes as this module keeps them.

    step = clip.step
    scene = clip.scene
    assert step is not None and scene is not None, "a kept clip is a scene step's"
    with transaction.atomic():
        Job.with_dropped.select_for_update().get(pk=scene.job_id)
        scene = Scene.objects.select_for_update().get(pk=scene.pk)
        if scene.steps.filter(
            kind__in=[
                SceneStep.Kind.STARTING_PICTURE,
                SceneStep.Kind.DRAW_SCENE_PICTURE,
                SceneStep.Kind.END_SCENE_PICTURE,
                SceneStep.Kind.CLIP,
                SceneStep.Kind.FILM_SCENE,
                HISTORICAL_SCENE_WORK,
            ],
            status=SceneStep.Status.RUNNING,
        ).exists():
            raise SceneBusy(f"scene {scene.number}'s picture or clip is being made")
        picture = scene.current_picture()
        if (
            stale.is_stale(step)
            or stale.current_audio(scene) != clip.made_from
            or (picture is not None and (clip.picture is None or clip.picture.step != picture.step))
        ):
            raise NoSuchVersion(
                f"scene {scene.number} has changed since that clip was made for it, so it no "
                "longer fits the scene"
            )
        require_key_moment_mark_for_replacement(scene, clip)
        SceneStep.objects.filter(pk=step.pk).update(status=SceneStep.Status.FINISHED)
        _keep_clip(scene, clip)
        if scene.job.session is not None:
            messages.add(
                scene.job.session,
                role=Message.Role.AGENT,
                ad=scene.job.number,
                carrying=[
                    messages.AttachedFile(
                        Attachment.Kind.VIDEO,
                        clip.file,
                        scene.number,
                        version_label(clip),
                        clip=clip,
                    )
                ],
            )


def what_the_judge_did(step: SceneStep, clip: ProducedItem) -> str:
    """Report the kept clip's findings for a historical clip step."""
    verdict = (clip.ruling or {}).get("verdict")
    if verdict == "not_checked":
        return " The clip judge couldn't check this clip, so it is kept unchecked."
    if verdict == "unsure":
        return (
            " The clip judge couldn't tell whether this clip is right, so it is kept for the "
            "shop owner to check."
        )
    if verdict == "fail":
        findings = " ".join(dict.fromkeys(clip_judge.still_failing(_ruling(clip))))
        return f" The kept clip has these findings: {findings}{_assemble_again(step)}"
    return _assemble_again(step)


def _assemble_again(step: SceneStep) -> str:
    """For a judge-fail fix resumed with the shop owner's answer: the producer assembles the
    ad again to show the scene's new clip (code never does)."""
    from jobs import owner_answers  # It imports the watcher, which imports this module.

    return _ad_behind(step) if owner_answers.answered(step) else ""


def _ad_behind(step: SceneStep) -> str:
    """When the scene's clip changed since the ad was last assembled, a sentence telling the
    producer to assemble it again; else nothing."""
    ad = latest(step.scene.job, ProducedItem.Kind.FINISHED_AD)
    newest = _newest_clip(step.scene)
    if ad is None or newest is None:
        return ""
    shown = {cut["scene"]: cut["clip"] for cut in ad.cuts}.get(step.scene.number)
    if shown is not None and ProducedItem.objects.filter(pk=shown, file=newest.file).exists():
        return ""
    return " The scene's clip changed since the ad was shown: assemble the ad again to show it."


def _ruling(clip: ProducedItem) -> dict[str, Any]:
    """The clip judge's ruling on `clip`, judged."""
    ruling: dict[str, Any] | None = clip.ruling
    assert ruling is not None, "the clip was judged"
    return ruling


def _judge_clip(step: SceneStep, clip: ProducedItem) -> None:
    """Have the clip judge rule on a B-roll clip against its sent list, keeping its ruling on
    the clip."""
    clip_judge.judge_clip(step, clip)


def collected_clip_file(step: SceneStep, *, remake: int = 0) -> str | None:
    """The clip already collected for this tool call, in order of its clip tries."""
    _, collecting = _clip_purposes(step)
    fetched = (
        _paid_calls(step.scene.job, collecting, charged_to=step.tool_call)
        .order_by("id")[remake:]
        .first()
    )
    if fetched is None or fetched.output is None:
        return None
    file = fetched.output["file"]
    assert isinstance(file, str)
    return file


def _make_clip(
    step: SceneStep,
    *,
    remake: int = 0,
    motion: str = "",
    sent: SentList | None = None,
    new_render_refusal: str = "",
) -> ProducedItem:
    """Make a clip from the Producer's saved picture or reference inputs.

    The submitted and collected model calls are checkpoints, so restarting collects
    the same clip without paying for another render. Historical sent lists are read
    by cards and the look. A new render can be refused while paid work is still recovered.
    """
    scene = step.scene
    job = scene.job
    picture, audio = step.picture, step.made_from
    if sent is None:
        raise ClipFailed("An H3 clip needs a starting picture or saved references.")
    handoff = sent_handoff(step, sent)
    making, collecting = _clip_purposes(step)

    def tell_its_slow() -> None:
        messages.add(
            step.tool_call.session,
            role=Message.Role.AGENT,
            ad=job.number,
            text=(
                f"Scene {scene.number}'s clip is taking longer than usual. It's still being "
                "made, and I'll tell you when it's ready."
            ),
        )

    # A clip fetched before the worker stopped is kept, whichever video model made it.
    # The step's first clip is the first fetched for it, and each remake the next.
    file = collected_clip_file(step, remake=remake)
    if file is None:
        video_id = _clip_asked_for(step, handoff, making, collecting, remake=remake)
        if video_id is None:
            if new_render_refusal:
                from agents.loop import Refused

                raise Refused(new_render_refusal)
            video_id = _ask_for_clip(job, making, handoff)
        file = collect_clip(job=job, purpose=collecting, video_id=video_id, when_slow=tell_its_slow)
    # H3's own sound and full picture are kept. Earlier B-roll clips instead receive their
    # separate line audio; earlier talking clips already speak that audio.
    with tempfile.TemporaryDirectory() as folder:
        made = Path(folder) / "clip.mp4"
        made.write_bytes(file_store.read(file))
        seconds = assembly.seconds_of(made)
    with transaction.atomic():
        # PassNote uses this same lock to count a saved clip and replace a running note.
        Job.with_dropped.select_for_update().get(pk=job.pk)
        clip = ProducedItem.objects.create(
            job=job,
            scene=scene,
            step=step,
            kind=ProducedItem.Kind.CLIP,
            version=_next_version(scene, ProducedItem.Kind.CLIP),
            file=file,
            seconds=seconds,
            made_from=audio,
            picture=picture,
            remake=remake or None,
            motion_prompt=motion,
            # The change it was made for, as its version's label: the producer's note.
            change=step.note,
        )
        if sent is not None:
            # Kept with the clip, before it is shown anywhere, so its card shows what it was
            # sent.
            library.keep_sent_list(clip, sent)
    return clip


def sent_handoff(step: SceneStep, sent: library.SentList) -> BrollClipHandoff:
    """Send the scene agent's picture and optional page-video piece, at the saved length
    or the length calculated from the written line."""
    seconds = sent.seconds or h3_clip_seconds(len(step.line.split()))
    videos = dict(step.scene.job.product.videos.values_list("position", "file"))
    if sent.mode == "start_frame":
        if sent.starting_picture is None:
            raise ClipFailed("A clip in start-frame mode needs a starting picture.")
        return BrollClipHandoff(
            starting_picture=sent.starting_picture.file,
            end_picture=sent.end_picture.file if sent.end_picture else None,
            seconds=seconds,
            prompt=sent.prompt,
            prompt_enhancement=False,
        )
    if sent.mode != "reference":
        raise ClipFailed("A B-roll clip needs its filming mode.")
    examples = (
        [
            sent.starting_picture.file,
            *([sent.end_picture.file] if sent.end_picture else []),
        ]
        if sent.starting_picture is not None
        else [picture.file for picture in sent.pictures]
    )
    return BrollClipHandoff(
        example_pictures=examples,
        reference_videos=[
            ReferenceVideo(
                file=piece.file,
                video=videos[piece.video],
                start=piece.start,
                end=piece.end,
                trim=piece.trim,
            )
            for piece in sent.pieces
        ],
        seconds=seconds,
        prompt=sent.prompt,
        prompt_enhancement=False,
    )


def bring_back_clip(
    clip: ProducedItem, *, picture: ProducedItem | None = None, back_to: int | None = None
) -> ProducedItem:
    """Make an earlier clip the scene's clip again, as its next version: the same file, step,
    picture, audio, movement, judge's ruling and change, with nothing made or paid for again (#132
    review, M1). The scene is finished, as it was when the clip was made. Going back to
    scene version `back_to` gives it the `picture` brought back with it, and says so."""
    scene = clip.scene
    assert scene is not None, "a clip belongs to a scene"
    with transaction.atomic():
        Job.with_dropped.select_for_update().get(pk=scene.job_id)
        again = ProducedItem.objects.create(
            job=clip.job,
            scene=scene,
            step=clip.step,
            kind=ProducedItem.Kind.CLIP,
            version=_next_version(scene, ProducedItem.Kind.CLIP),
            file=clip.file,
            seconds=clip.seconds,
            made_from=clip.made_from,
            picture=picture or clip.picture,
            ruling=clip.ruling,
            motion_prompt=clip.motion_prompt,
            change=_gone_back(back_to) or clip.change,
            back_to=back_to,
            # The same file, so what it was sent.
            sent=clip.sent,
        )
        # H3 transcripts belong to the clip row. Restoring its identical file must
        # retain those words too; the original step keeps their paid provenance.
        transcript = (
            clip.job.produced.filter(
                kind=ProducedItem.Kind.TRANSCRIPT,
                made_from=clip,
                step__status=SceneStep.Status.FINISHED,
            )
            .order_by("version")
            .last()
        )
        if transcript is not None:
            ProducedItem.objects.create(
                job=clip.job,
                scene=scene,
                step=transcript.step,
                kind=ProducedItem.Kind.TRANSCRIPT,
                version=_next_version(scene, ProducedItem.Kind.TRANSCRIPT),
                text=transcript.text,
                words=transcript.words,
                made_from=again,
            )
        finish_with_clip(scene, again)
    return again


def bring_back_picture(
    picture: ProducedItem, *, back_to: int | None = None
) -> tuple[ProducedItem, bool]:
    """Make an earlier starting picture the scene's starting picture again, as its next
    version: the same file, step and change, so the same photo and prompts, with nothing made,
    judged or paid for again (#143, as `bring_back_clip`). Like any new picture, it plans a
    finished scene again: its clip shows the picture before it (#133). Going back to scene
    version `back_to` says so. Gives the picture brought back, and whether its scene was
    finished."""
    scene = picture.scene
    assert scene is not None, "a starting picture belongs to a scene"
    with transaction.atomic():
        again = ProducedItem.objects.create(
            job=picture.job,
            scene=scene,
            step=picture.step,
            kind=ProducedItem.Kind.STARTING_PICTURE,
            version=_next_version(scene, ProducedItem.Kind.STARTING_PICTURE),
            file=picture.file,
            text=picture.text,
            ruling=picture.ruling,
            sent=picture.sent,
            change=_gone_back(back_to) or picture.change,
            back_to=back_to,
        )
        return again, scene.plan_again()


def _gone_back(back_to: int | None) -> str:
    """The change going back to scene version `back_to` is, as its label: "back to v2"."""
    return f"back to v{back_to}" if back_to is not None else ""


# --- A scene's versions, and going back to one (fix redesign, decisions 8 and 17) ----------


@dataclass(frozen=True)
class Version:
    """One version of a scene, as the shop owner was shown it: a starting picture and the clip
    made from it, numbered from 1 in the order shown. A new picture starts one, its clip to
    come; a new clip of the same picture is one of its own, and so is each try the fixing agent
    filmed of a clip the judge failed. The line lives on its own: a version keeps the line
    its clip says, or its picture was made for (Julian 2026-10-16 22:39, "the picture is
    a picture and the line is a line")."""

    number: int
    # The change it was made for, in the shop owner's words; blank for the first making.
    change: str
    # None for a B-roll scene made from example pictures, which has none.
    picture: ProducedItem | None
    # None until its clip is made.
    clip: ProducedItem | None
    # For a version brought back by going back, the version gone back to.
    back_to: int | None
    # For a clip of a step whose first clip was filmed again, which try it is: "try 1".
    tried: str = ""

    @property
    def label(self) -> str:
        """How the shop owner and the agent deciding fixes see it named: "v1 first version",
        then the change it was made for, as "v2 black toilet" (decision 17), and which try it
        is of a clip filmed again, as "v3 black toilet (try 1)"."""
        tried = f" ({self.tried})" if self.tried and self.tried != self.change else ""
        return f"v{self.number} {_short(self.change) or 'first version'}{tried}"

    @property
    def line(self) -> str:
        """The line its clip says, or its picture was made for while it has no clip."""
        made = self.clip or self.picture
        return made.step.line if made is not None and made.step is not None else ""


# The longest change a version's label names in full: a longer one, such as a producer's
# note of several sentences, is named by its first sentence, or cut at a word.
LONGEST_LABEL = 60


def _short(change: str) -> str:
    """`change` as a version's label names it: whole up to LONGEST_LABEL characters, else its
    first sentence when that fits, else cut at the last word that fits, with an ellipsis."""
    if len(change) <= LONGEST_LABEL:
        return change
    first = change.split(". ", 1)[0].rstrip(".")
    if len(first) <= LONGEST_LABEL:
        return first
    return change[: LONGEST_LABEL - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def versions(scene: Scene, *, landing: Sequence[ProducedItem] = ()) -> list[Version]:
    """The scene's versions, oldest first: each starting picture it was shown and each clip
    kept, in the order made, a clip joining the version of its picture until that has one. A
    step still running has shown nothing yet, but `landing`, what a step is about to show."""
    from . import scene_pictures

    shown = [
        made
        for made in scene.produced.filter(
            kind__in=[ProducedItem.Kind.STARTING_PICTURE, ProducedItem.Kind.CLIP]
        )
        .select_related("step", "picture")
        .order_by("created_at", "id")
        if made in landing or _was_shown(made)
    ]
    # A scene agent may film from an earlier draw after already filming a clip from a
    # later one. The earlier picture enters the history with its first clip, so it cannot
    # insert a version before a clip the owner already saw. Explicit restores keep their slot.
    filmed_pictures = {made.picture_id for made in shown if made.kind == ProducedItem.Kind.CLIP}
    pictures_with_clips = {
        made.pk: made
        for made in shown
        if made.kind == ProducedItem.Kind.STARTING_PICTURE
        and made.pk in filmed_pictures
        and made.back_to is None
        and scene_pictures.from_agent(made)
    }
    found: list[Version] = []
    for made in shown:
        last = found[-1] if found else None
        tried = _tried(made)
        if made.kind == ProducedItem.Kind.STARTING_PICTURE:
            if made.pk not in pictures_with_clips:
                found.append(Version(len(found) + 1, made.change, made, None, made.back_to))
            continue
        picture = pictures_with_clips.pop(made.picture_id, None) if made.picture_id else None
        if (
            last is not None
            and last.clip is None
            and last.picture is not None
            and made.picture is not None
            and made.picture.file == last.picture.file
        ):
            # A clip brought back with an earlier picture is still of the picture shown.
            found[-1] = Version(last.number, last.change, last.picture, made, last.back_to, tried)
        else:
            found.append(
                Version(
                    len(found) + 1,
                    picture.change if picture is not None else made.change,
                    made.picture,
                    made,
                    made.back_to,
                    tried,
                )
            )
    return found


def _tried(made: ProducedItem) -> str:
    """Which try a clip is, when its step's first clip was filmed again: blank otherwise."""
    step = tried_at(made) if made.kind == ProducedItem.Kind.CLIP else made.step
    if made.kind != ProducedItem.Kind.CLIP or step is None or step.kind != SceneStep.Kind.CLIP:
        return ""
    tries = _clip_tries(step)
    if len(tries) == 1 or made not in tries:
        return ""
    return try_name(made)


def motion_of(clip: ProducedItem) -> str:
    """How a B-roll clip was asked to move: its own prompt for a remade clip, else its step's
    for a clip made from a note, else as its picture's step planned."""
    step = clip.step
    planned = step.picture_step if step is not None else None
    return (
        clip.motion_prompt
        or (step.motion_prompt if step is not None else "")
        or (planned.motion_prompt if planned is not None else "")
    )


def _was_shown(made: ProducedItem) -> bool:
    """Whether the shop owner was shown a scene's starting picture or clip: one its step
    finished with. Every clip a clip step made is, its first and each try the fixing agent
    filmed of it, and any brought back. Of a step's clip the old auto-fix remade (a job
    made before the fixing agent), only the one kept was, unless the chat showed every one
    to pick from (#180)."""
    step = made.step
    if step is None:
        return True
    if made.kind == ProducedItem.Kind.STARTING_PICTURE:
        from . import scene_pictures

        if scene_pictures.from_agent(made):
            return (
                step.kind == HISTORICAL_SCENE_WORK or step.status == SceneStep.Status.FINISHED
            ) and scene_pictures.visible(made)
    if step.status != SceneStep.Status.FINISHED:
        return False
    remakes = _old_remakes(step) if made.kind == ProducedItem.Kind.CLIP else []
    if not remakes:
        return True
    tries = [step.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("id")[0], *remakes]
    if made not in tries or _old_tries_were_shown(step, tries):
        # Brought back, or shown to pick from.
        return True
    failed = [auto_fix.failed_answers(clip.ruling or {"verdict": "pass"}) for clip in tries]
    return made == tries[-1] and auto_fix.clip_to_keep(failed) == len(tries) - 1


def _old_remakes(step: SceneStep) -> list[ProducedItem]:
    """The remakes the old auto-fix (#155) made of a clip step's clip the judge failed, kept
    in the step itself, oldest first: none for a step made since, whose tries the fixing
    agent films in steps of their own. A try's own step holds only its try, numbered as a
    remake but no remake of a first clip in its step: it has none."""
    clips = step.produced.filter(kind=ProducedItem.Kind.CLIP)
    first = clips.order_by("id").first()
    if first is None or first.remake is not None:
        return []
    return list(clips.filter(remake__isnull=False).order_by("remake"))


def _old_tries_were_shown(step: SceneStep, tries: list[ProducedItem]) -> bool:
    """Whether the chat showed the shop owner every one of an old auto-fix's clips, the judge
    failing each, to pick from (#180)."""
    every_one_failed = all((clip.ruling or {}).get("verdict") == "fail" for clip in tries)
    return every_one_failed and step.tries_shown.exists()


def version_label(made: ProducedItem) -> str:
    """The label of the scene version a starting picture or clip about to be shown is in."""
    assert made.scene is not None, "a starting picture or clip belongs to a scene"
    landing = [made]
    step = tried_at(made) if made.kind == ProducedItem.Kind.CLIP else made.step
    if (
        made.kind == ProducedItem.Kind.CLIP
        and step is not None
        and step.kind == SceneStep.Kind.CLIP
    ):
        # Every try lands with the one kept, each its own version.
        landing = [*_clip_tries(step), made]
    return next(
        (
            version.label
            for version in reversed(versions(made.scene, landing=landing))
            if made in (version.picture, version.clip)
        ),
        "",
    )


class NoSuchVersion(Exception):
    """Going back to a version the scene doesn't have."""


class NothingToBringBack(NoSuchVersion):
    """Going back to a version with no starting picture (a B-roll scene made from example
    pictures) after the scene's line changed: its clip no longer says the line, and there is
    no picture to make a new one from."""


class SceneBusy(Exception):
    """Going back while the scene's starting picture or clip is being made, which would land
    on top of what was brought back."""


@dataclass(frozen=True)
class GoneBack:
    # The new top version: the picture brought back, and the clip too unless it is to make.
    version: Version
    # Whether its clip must be made from its picture, with the scene's line as it stands:
    # paid, through the clip step and its judge as any clip. The scene is planned until then.
    clip_to_make: bool


def go_back(scene: Scene, number: int, *, show: bool = True) -> GoneBack:
    """Restore the version's picture, clip and filmed scene row together.

    Nothing is made or checked again when the voice and presenter still match. A version
    with an old voice or presenter restores its row and picture for an agreed paid refilm;
    callers must obtain consent to refilm first. Card swaps omit the duplicate
    attachments but still post the restoration notice. Refuses while the scene is busy.
    """
    with transaction.atomic():
        Job.with_dropped.select_for_update().get(pk=scene.job_id)
        Scene.objects.select_for_update().get(pk=scene.pk)
        # Whether the clip still says the line is read from the scene as it now stands.
        scene.refresh_from_db()
        if scene.steps.filter(
            kind__in=[
                SceneStep.Kind.STARTING_PICTURE,
                SceneStep.Kind.DRAW_SCENE_PICTURE,
                SceneStep.Kind.END_SCENE_PICTURE,
                SceneStep.Kind.CLIP,
                SceneStep.Kind.FILM_SCENE,
                HISTORICAL_SCENE_WORK,
            ],
            status=SceneStep.Status.RUNNING,
        ).exists():
            raise SceneBusy(f"scene {scene.number}'s picture or clip is still being made")
        return _bring_back(scene, number, show=show)


def _bring_back(scene: Scene, number: int, *, show: bool) -> GoneBack:
    """go_back's work, the scene locked and read as it stands, in its transaction."""
    with transaction.atomic():
        shown = versions(scene)
        if not 1 <= number <= len(shown):
            raise NoSuchVersion(
                f"scene {scene.number} has versions 1 to {len(shown)}, not {number}"
            )
        earlier = shown[number - 1]
        before = (scene.line, scene.shows)
        if earlier.clip is not None:
            _shown_again_for(scene, earlier.clip)
        free = earlier.clip is not None and not version_refilm_reason(scene, earlier.clip)
        if earlier.clip is not None and free:
            require_key_moment_mark_for_replacement(scene, earlier.clip)
        for field, value in version_scene_row(earlier).items():
            setattr(scene, field, value)
        # This exact row and clip were checked together when filmed.
        if earlier.clip is not None:
            scene.fact_checked = True
            scene.fact_check_input = ""
            scene.fact_problems = []
        scene.save()
        changed = before != (scene.line, scene.shows)
        # A scene showing the product has no starting picture: its clip is made again from
        # its sent list (spec #210 point 19).
        if earlier.picture is None and not free and not scene.shows:
            raise NothingToBringBack(
                f"scene {scene.number}'s version {number} has no starting picture, and its "
                "clip no longer says the scene's line"
            )
        _use_the_photos_of(scene, earlier)
        picture = (
            bring_back_picture(earlier.picture, back_to=number)[0]
            if earlier.picture is not None
            else None
        )
        if earlier.clip is not None and free:
            clip = bring_back_clip(earlier.clip, picture=picture, back_to=number)
        else:
            clip = None
            scene.plan_again()
        # The bring-backs set the status through their own copy of the scene.
        scene.refresh_from_db(fields=["status"])
        top = versions(scene)[-1]
        if show and scene.job.session is not None:
            messages.add(
                scene.job.session,
                role=Message.Role.AGENT,
                ad=scene.job.number,
                text=restored_version_message(scene, number, changed=changed) if free else "",
                carrying=[
                    messages.AttachedFile(
                        kind,
                        made.file,
                        scene.number,
                        top.label,
                        clip=made if kind == Attachment.Kind.VIDEO else None,
                    )
                    for kind, made in (
                        (Attachment.Kind.PICTURE, picture),
                        (Attachment.Kind.VIDEO, clip),
                    )
                    if made is not None
                ],
            )
        if not show and free and scene.job.session is not None:
            post_notice(
                scene.job,
                notices.REPLY,
                restored_version_message(scene, number, changed=changed),
                Message.Level.INFO,
            )
        return GoneBack(top, clip_to_make=not free)


def version_scene_row(version: Version) -> dict[str, Any]:
    """The row this version was filmed for; old clips keep their step snapshot."""
    made = version.clip or version.picture
    if made is None or made.step is None:
        return {}
    step = made.step
    row = {
        "line": step.line,
        "owner_words": [],
        "shows": step.shows,
        **{field: getattr(step, snapshot) for field, snapshot in STEP_BROLL_FIELDS.items()},
        **{field: getattr(step, field) for field in CLIP_ONLY_INPUTS},
    }
    # Copies keep the original file and step, but have no AgentFixTry of their own.
    filmed = AgentFixTry.objects.filter(clip__file=made.file, clip__scene=made.scene).first()
    if filmed is not None:
        row.update(filmed.scene_row)
    row.update(
        {name: value for name, value in step.plan_choices.items() if name != "cast_portraits"}
    )
    # Before whole-version restores, a try kept the talking style but not the explicit
    # kind. Older talking steps instead left their action or B-roll labels blank.
    if "kind" not in row:
        talking = bool(row.get("talking_style")) or not row["shows"] or not row["person_shown"]
        row["kind"] = Scene.Kind.TALKING if talking else Scene.Kind.BROLL
    row.setdefault("kind_why", "")
    return row


def version_refilm_reason(scene: Scene, clip: ProducedItem) -> str:
    """Only a changed voice or presenter prevents reusing an already filmed version."""
    if scene.people is None and not clip_voice_is_current(scene, clip):
        return "made with the old voice"
    expected = copy(scene)
    for name, value in version_scene_row(Version(0, "", clip.picture, clip, None)).items():
        setattr(expected, name, value)
    if expected.people is not None and not clip_voice_is_current(expected, clip):
        return "made with the old voice"
    if clip.step is not None and clip.step.portrait_id is not None:
        current = _presenter_portrait(scene.job)
        if clip.step.portrait_id != (current.pk if current is not None else None):
            return "made with the old presenter"
    if not clip_presenter_is_current(expected, clip):
        return "made with the old presenter"
    return ""


def version_refilm_offer(scene: Scene, version: Version) -> str:
    """Ask the owner before restoring a version that needs filming again."""
    assert version.clip is not None
    reason = version_refilm_reason(scene, version.clip)
    return f"v{version.number} was {reason}. Would you like to refilm it?"


def restored_version_message(scene: Scene, number: int, *, changed: bool) -> str:
    text = f"Scene {scene.number}'s v{number} is back."
    if changed:
        shows = (scene.shows or "the presenter talking to camera").rstrip(".!?")
        text += f" Says: “{scene.line}” Shows: {shows}."
    return text


def go_back_is_free(scene: Scene, number: int) -> bool:
    """Whether the whole version can return with its current voice and presenter."""
    made = versions(scene)
    if not 1 <= number <= len(made):
        raise NoSuchVersion(f"scene {scene.number} has versions 1 to {len(made)}, not {number}")
    clip = made[number - 1].clip
    return clip is not None and not version_refilm_reason(scene, clip)


def clip_voice_is_current(scene: Scene, clip: ProducedItem) -> bool:
    """Use H3's voice snapshot, or the approved-change checkpoint for older clips.

    Historical talking clips have no sent list. Keep them that way: writing a partial
    sent list would make old cards unreadable. A committed later voice change makes
    every earlier clip stale, including those without a text snapshot.
    """
    from agents import voice_changes

    if scene.sound == "music":
        return True
    if scene.people is not None:
        planned_voice, _, _ = scene_speech(scene)
        return (clip.sent or {}).get("voice_words") == planned_voice
    started = clip.step.started_at if clip.step is not None else clip.created_at
    if voice_changes.changed_after(scene.job, started):
        return False
    earlier_words = (clip.sent or {}).get("voice_words")
    return earlier_words is None or earlier_words in {
        voice_words(scene.job),
        _older_voice_words(scene.job),
    }


def clip_presenter_is_current(scene: Scene, clip: ProducedItem) -> bool:
    """Keep old talking snapshots usable, while honoring a real presenter remake.

    Talking steps historically kept no portrait when their B-roll face label was blank.
    Their starting picture's sent list still identifies the presenter. Older clips without
    that record use the portrait present when the original file was made, never when a
    later free restore copied it.
    """
    if scene.people is not None:
        from .cast import portrait_keys

        return bool(
            clip.step and clip.step.plan_choices.get("cast_portraits") == portrait_keys(scene)
        )
    if scene.kind != Scene.Kind.TALKING or (clip.step and clip.step.portrait_id is not None):
        return True
    current = _presenter_portrait(scene.job)
    portrait_id = None
    if clip.picture is not None:
        from .scene_pictures import _place_inputs

        files = _place_inputs(clip.picture)
        if current is not None and current.file in files:
            return True
        places = scene.job.produced.filter(file__in=files, person__isnull=False)
        if current is not None and places.filter(person=current).exists():
            return True
        portrait_id = (
            scene.job.produced.filter(kind=ProducedItem.Kind.PORTRAIT, file__in=files)
            .values_list("pk", flat=True)
            .first()
        ) or (places.values_list("person_id", flat=True).first())
    if portrait_id is None:
        original = scene.produced.filter(kind=ProducedItem.Kind.CLIP, file=clip.file).earliest(
            "created_at", "pk"
        )
        portrait_id = (
            scene.job.produced.filter(
                kind=ProducedItem.Kind.PORTRAIT,
                created_at__lte=(
                    original.step.started_at if original.step is not None else original.created_at
                ),
            )
            .order_by("-created_at", "-pk")
            .values_list("pk", flat=True)
            .first()
        )
    return portrait_id == (current.pk if current is not None else None)


def _presenter_portrait(job: Job) -> ProducedItem | None:
    """The first presenter of an earlier plan, including after it gained a named cast."""
    from .cast import portrait
    from .plan_form import EARLIER_PRESENTER

    return portrait(job, EARLIER_PRESENTER)


def stale_clip_reason(scene: Scene, clip: ProducedItem) -> str:
    """Explain a kept version that cannot finish the scene as it stands now."""
    scene.refresh_from_db()
    if says_the_line_as_it_stands(scene, clip):
        return ""
    changed = []
    if clip.step is not None:
        now = SceneStep.snapshot(scene)
        for field, name in (("place", "place"), ("portrait", "person"), ("line", "line")):
            if getattr(clip.step, field) != now[field]:
                changed.append(name)
    if not clip_presenter_is_current(scene, clip) and "person" not in changed:
        changed.append("person")
    if not clip_voice_is_current(scene, clip):
        changed.append("voice")
    reason = " and ".join(changed) or "scene inputs"
    return (
        f"Scene {scene.number} needs filming again: its {reason} changed since this clip was sent. "
        "The old clip stays a version; it cannot finish the current scene."
    )


def finish_with_clip(scene: Scene, clip: ProducedItem | None) -> bool:
    """Only a clip made for the live scene may mark it finished."""
    with transaction.atomic():
        Job.with_dropped.select_for_update().get(pk=scene.job_id)
        scene.refresh_from_db()
        if clip is not None and says_the_line_as_it_stands(scene, clip):
            _keep_clip(scene, clip)
            return True
        scene.status = Scene.Status.PLANNED
        scene.save(update_fields=["status"])
        post_notice(
            scene.job,
            notices.SCENE_CLIP_NOT_CURRENT,
            stale_clip_reason(scene, clip)
            if clip is not None
            else f"Scene {scene.number} needs filming again: no clip exists for its "
            "restored finished status.",
            Message.Level.PROBLEM,
            scene=scene.number,
        )
    return False


def _keep_clip(scene: Scene, clip: ProducedItem) -> None:
    """Finish the scene and expire any ranges that belong to a previous clip."""
    scene.status = Scene.Status.FINISHED
    fields = ["status"]
    if (scene.cut_window or {}).get("clip") not in (None, clip.pk):
        scene.cut_window = {"cleared": True}
        fields.append("cut_window")
    if (scene.clean_seconds or {}).get("clip") not in (None, clip.pk):
        scene.clean_seconds = None
        fields.append("clean_seconds")
    if (scene.key_moment_seconds or {}).get("clip") not in (None, clip.pk):
        scene.key_moment_seconds = (
            {"required": True} if scene.pk == scene.job.key_moment_id else None
        )
        fields.append("key_moment_seconds")
    scene.save(update_fields=fields)


def require_key_moment_mark_for_replacement(scene: Scene, clip: ProducedItem) -> None:
    """Before adopting footage, distinguish a new choice from unchanged historical footage."""
    if scene.pk != scene.job.key_moment_id or scene.key_moment_seconds is not None:
        return
    from . import card_versions

    previous = card_versions.last_selected_clip(scene)
    if previous is None or previous.file != clip.file:
        scene.key_moment_seconds = {"required": True}
        scene.save(update_fields=["key_moment_seconds"])


def says_the_line_as_it_stands(scene: Scene, clip: ProducedItem) -> bool:
    """Whether `clip` still says the scene's line, in the person's voice, and was made for
    what the scene shows: the clip the ad is assembled from, if it were the newest."""
    if not clip_voice_is_current(scene, clip) or not clip_presenter_is_current(scene, clip):
        return False
    if clip.made_from_id is None:
        return scene.produced.filter(
            pk=clip.pk, **SceneStep.made_for(scene, through="step__")
        ).exists()
    audio = clip.made_from
    return (
        audio is not None
        and audio.made_from == latest(scene.job, ProducedItem.Kind.VOICE)
        and scene.produced.filter(
            pk=clip.pk, **SceneStep.made_for(scene, through="step__")
        ).exists()
    )


def _use_the_photos_of(scene: Scene, version: Version) -> None:
    """Have the scene use the shop owner's photos `version` was made with, and only those:
    any used since is set aside, and any dropped since is used again."""
    rows = {
        row.pk
        for made in (version.picture, version.clip)
        if made is not None and made.step is not None
        for row in made.step.reference_photos.all()
    }
    scene.photos_in_use().exclude(pk__in=rows).update(set_aside_at=timezone.now())
    scene.reference_photos.filter(pk__in=rows).update(set_aside_at=None)


def _ask_for_clip(job: Job, making: str, handoff: BrollClipHandoff) -> str:
    """Ask the video model for the clip `handoff` describes, and pay for it. Gives its id."""
    return submit_broll_clip(
        job=job,
        purpose=making,
        starting_picture_key=handoff.starting_picture,
        end_picture_key=handoff.end_picture,
        example_picture_keys=handoff.example_pictures,
        seconds=handoff.seconds,
        prompt=handoff.prompt,
        reference_videos=handoff.reference_videos,
        prompt_enhancement=handoff.prompt_enhancement,
    )


def _clip_purposes(step: SceneStep) -> tuple[str, str]:
    """What a scene's clip is asked for and collected as: talking clips and B-roll ones are
    each made by their own video model."""
    return "make_broll_clip", "collect_broll_clip"


def _clip_asked_for(
    step: SceneStep,
    handoff: BrollClipHandoff,
    making: str,
    collecting: str,
    *,
    remake: int = 0,
) -> str | None:
    """The id of a clip already paid for with this same handoff that may still be made, so
    it is waited for rather than paid for again: asked for by this step before the worker
    stopped, or by an earlier one that stopped or gave up while the video service was down.
    None if there is none, or the video model said it couldn't make it, or it was fetched:
    then it was kept, or it was refused. `making` and `collecting` are the purposes this kind
    of clip is asked for and collected as."""
    job = step.scene.job
    if making not in catalog.MODEL_FOR_PURPOSE or collecting not in catalog.MODEL_FOR_PURPOSE:
        raise ClipFailed("this clip purpose was retired, so its paid render cannot be collected")
    # The step's first clip is the first asked for by it, and each remake the next.
    asked_by_this_step = (
        job.model_calls.filter(
            purpose=making, outcome=ModelCall.Outcome.SUCCEEDED, tool_call=step.tool_call
        )
        .order_by("id")[remake:]
        .first()
    )
    if asked_by_this_step is not None and asked_by_this_step.output is not None:
        # Such as one asked of the old Boreal before Boreal-H3 replaced it: no service here
        # can wait for it, and asking again might pay twice.
        if asked_by_this_step.model != catalog.MODEL_FOR_PURPOSE[making]:
            raise ClipFailed(
                f"it was asked of {asked_by_this_step.model}, a video model no longer used, "
                "so it can't be collected"
            )
        return str(asked_by_this_step.output["video_id"])
    asked = job.model_calls.filter(
        purpose=making, outcome=ModelCall.Outcome.SUCCEEDED, handoff=handoff.model_dump()
    ).last()
    if asked is None or asked.output is None:
        return None
    video_id = str(asked.output["video_id"])
    collected = job.model_calls.filter(purpose=collecting, handoff={"video_id": video_id})
    # Given up on while the service was down, it may still be made. Failed (ClipFailed),
    # it never will be.
    failed = collected.filter(error__startswith=f"{ClipFailed.__name__}:").exists()
    fetched = collected.filter(outcome=ModelCall.Outcome.SUCCEEDED).exists()
    return None if failed or fetched else video_id


def clip_transcript(clip: ProducedItem) -> ProducedItem | None:
    """The words timed in this exact clip, or in its line audio for historical clips."""
    assert clip.scene is not None
    return (
        clip.scene.produced.filter(
            kind=ProducedItem.Kind.TRANSCRIPT,
            step__status=SceneStep.Status.FINISHED,
            made_from=clip if clip.made_from_id is None else clip.made_from,
        )
        .order_by("version")
        .last()
    )


def timed_caption_words(transcript: ProducedItem | None, *, line: str) -> list[dict[str, Any]]:
    """The written line timed for this clip, shared by the finished ad and its preview."""
    words = transcript.words if transcript is not None else []
    return assembly.timed_script(line, words) if words else []


@dataclass(frozen=True)
class SceneCut:
    """A planned scene and its retained footage, if it has any."""

    scene: Scene
    clip: ProducedItem | None = None
    transcript: ProducedItem | None = None


@dataclass(frozen=True)
class AdTimeline:
    cuts: list[assembly.Cut]
    captions: list[assembly.Caption]
    heard: list[list[dict[str, Any]]]
    notices: list[tuple[notices.Kind, str]]
    windows: list[tuple[float, float] | None]
    adjustments: list[str]
    music_timing: MusicTiming | None = None
    repeat_music: bool = False
    beat_cuts: tuple[int, ...] = ()
    end_card_seconds: float = END_CARD_SECONDS
    ending: MusicJoin | NoEnding | None = None

    @property
    def music_join(self) -> MusicJoin | None:
        return self.ending if isinstance(self.ending, MusicJoin) else None

    def ending_record(self) -> dict[str, Any] | None:
        """How the music ends, as saved on the finished ad (ProducedItem.music_ending)."""
        if isinstance(self.ending, MusicJoin):
            return self.ending.record()
        if isinstance(self.ending, NoEnding):
            return {"faded": self.ending.why}
        return None

    @property
    def end_card_start(self) -> float:
        return self.cuts[-1].end

    @property
    def seconds(self) -> float:
        return round(self.end_card_start + self.end_card_seconds, 3)

    def describe(self) -> list[str]:
        result = [*self.adjustments, *(text for _, text in self.notices)]
        length = self.music_timing.seconds if self.music_timing is not None else 0.0
        if self.repeat_music and 0 < length < self.seconds:
            result.append(
                f"The saved music lasts {length:g} seconds. It will be repeated to cover "
                f"all {self.seconds:g} seconds through the end card."
            )
        result.extend(
            (
                f"Scene {cut.scene} uses clip seconds {cut.clip_start:g} to {cut.clip_end:g}. "
                if cut.clip is not None
                else f"Scene {cut.scene} has no clip. "
            )
            + f"In the ad it plays from {cut.start:g} to {cut.end:g}."
            for cut in self.cuts
        )
        result.append(
            f"End card starts at {self.end_card_start:g}. The ad is {self.seconds:g} seconds long."
        )
        if line := music_ending_line(self.ending_record()):
            result.append(line)
        return result

    def records(self) -> list[dict[str, Any]]:
        """Keep the requested windows as well as the effective cuts for later joins."""
        return [
            asdict(cut) | ({"window": list(window)} if window is not None else {})
            for cut, window in zip(self.cuts, self.windows, strict=True)
        ]

    def matches(self, saved: list[dict[str, Any]]) -> bool:
        # Earlier cuts recorded their voice window, but had no explicit sound flag.
        return [
            {"sounded": cut.get("voice_clip_end", 0) > cut.get("voice_clip_start", 0), **cut}
            for cut in saved
        ] == self.records()


def clip_window(scene: Scene, clip_id: int) -> tuple[float, float] | None:
    """The requested window only applies to the exact kept clip it was chosen for."""
    return clip_time_range(scene.cut_window, clip_id)


def clip_time_range(
    saved: Mapping[str, float | int] | None, clip_id: int
) -> tuple[float, float] | None:
    """Read a saved source range when it belongs to this exact kept clip."""
    if saved is None or saved.get("clip") != clip_id:
        return None
    return saved["start"], saved["end"]


def _bounded_cut(
    window: tuple[float, float] | None, clean: tuple[float, float] | None, seconds: float
) -> tuple[float, float]:
    if clean is None:
        return window if window is not None else (0.0, seconds)
    if window is not None:
        start, end = max(window[0], clean[0]), min(window[1], clean[1])
        if start < end:
            return start, end
    return clean


def _same_cut_window(first: tuple[float, float], second: tuple[float, float]) -> bool:
    return all(round(a, 3) == round(b, 3) for a, b in zip(first, second, strict=True))


def key_moment_cut_problem(job: Job, scenes: list[SceneCut], timeline: AdTimeline) -> str:
    """A join must retain the mark for the current key-moment clip."""
    for part, cut in zip(scenes, timeline.cuts, strict=True):
        scene, clip = part.scene, part.clip
        if scene.pk != job.key_moment_id or clip is None or scene.key_moment_seconds is None:
            continue
        moment = clip_time_range(scene.key_moment_seconds, clip.pk)
        if moment is None:
            return (
                f"Scene {scene.number} is the key moment. Mark key_moment_seconds with "
                "set_cut_windows before joining."
            )
        return key_moment.window_problem(
            scene.number,
            moment,
            (cut.clip_start, cut.clip_end),
            ad_range=(cut.start, cut.end),
            text_on_timeline=bool(job.words_page) or any(part.clip is None for part in scenes),
        )
    return ""


def _words_in_window(words: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    return [
        word
        for word in words
        for first, past in [(word.get("start"), word.get("end"))]
        if isinstance(first, (int, float))
        and isinstance(past, (int, float))
        and first < end
        and past > start
    ]


def _first_window_frame(clip: ProducedItem, start: float, end: float) -> float:
    """Validate the raw picture window before the cut is placed on the ad clock."""
    assert clip.scene is not None and clip.seconds is not None
    length = f"Scene {clip.scene.number}'s clip is {clip.seconds:g} seconds long."
    if end - start < 1 / assembly.FRAME_RATE - 1e-9:
        raise assembly.InvalidCutWindow(
            f"{length} Choose a window long enough for at least one frame of the ad."
        )
    with tempfile.TemporaryDirectory() as folder:
        media = Path(folder) / "clip"
        media.write_bytes(file_store.read(clip.file))
        try:
            frame = assembly.first_frame_at_or_after(media, start)
        except assembly.AssemblyFailed as failed:
            raise assembly.InvalidCutWindow(
                f"{length} Its video frames couldn't be read."
            ) from failed
    if frame is None or frame >= end:
        raise assembly.InvalidCutWindow(
            f"{length} There is no video frame in that window. Choose a wider window."
        )
    return frame


def same_music_ending(saved: dict[str, Any] | None, record: dict[str, Any] | None) -> bool:
    """Whether a finished ad's music ended as `record` says: a fade is how ads joined before
    music endings were recorded (`saved` blank) ended too."""
    return saved == record or (saved is None and (record is None or "faded" in record))


def music_ending_line(record: dict[str, Any] | None) -> str:
    """One line on how the ad's music ends, from its saved record (ProducedItem.music_ending)."""
    if not record:
        return ""
    if "faded" in record:
        return (
            "The music fades out at the end instead of ending on its own last chord: "
            f"{record['faded']}."
        )
    joined = "on a beat" if record["on_beat"] else "at a quiet matching moment"
    return (
        f"The music ends on its song's own last chord at {record['hit']:g} seconds, joined to "
        f"the song's ending {joined} at {record['seam']:g} seconds."
    )


def ad_timeline(
    scenes: list[SceneCut],
    music: ProducedItem | None,
    *,
    job: Job | None = None,
) -> AdTimeline:
    """Fit the ad's cuts in order, preserving the sound of each speaking or voice-over cut.

    Only the spoken cuts use word times. Fit the rest of the footage to the music's beats
    where possible, starting from the actual lengths of the spoken and text-only cuts.
    Report the fallbacks with the timeline, so an ad assembled again from the same cuts
    need not record them twice.
    """
    job = job or scenes[0].scene.job
    page = job.words_page

    measured: list[tuple[Scene, int | None, float]] = []
    sounded = []
    lengths = []
    clip_starts = []
    clip_end_limits = []
    spoken_ends = []
    keep_ends = []
    windows = []
    adjustments: list[list[str]] = []
    source_frames: list[float | None] = []
    heard = []
    timed = []
    last_words: list[float | None] = []
    first_word: float | None = None
    warnings: list[tuple[notices.Kind, str]] = []
    for part in scenes:
        scene, clip, transcript = part.scene, part.clip, part.transcript
        held = clip.seconds if clip is not None else scene.seconds
        assert held is not None, "every clip or only-text scene has a length"
        window = clip_window(scene, clip.pk) if clip is not None else None
        clean = clip_time_range(scene.clean_seconds, clip.pk) if clip is not None else None
        windows.append(window)
        clip_end_limits.append(clean[1] if clean is not None else None)
        keep_end = (
            window is None
            and clean is None
            and clip is not None
            and bool((clip.sent or {}).get("keep_final_frame"))
        )
        keep_ends.append(keep_end)
        begin, end = _bounded_cut(window, clean, held)
        changes: list[str] = []
        adjustments.append(changes)
        if clean is not None and window is not None and not _same_cut_window(window, (begin, end)):
            changes.append(
                f"Scene {scene.number}'s cut stays within its clean seconds "
                f"{clean[0]:g} to {clean[1]:g}."
            )
        sound = clip is not None and _keeps_clip_sound(scene)
        sounded.append(sound)
        if sound:
            words = transcript.words if transcript is not None else []
            speech = timed_caption_words(transcript, line=scene.line)
            if window is not None:
                before_words = begin, end
                begin, end = _bounded_cut(
                    assembly.whole_word_window(begin, end, words, clip_seconds=held), clean, held
                )
                for edge, before, after in zip(
                    ("start", "end"), before_words, (begin, end), strict=True
                ):
                    if round(before, 3) != round(after, 3):
                        changes.append(
                            f"Scene {scene.number}'s window {edge} moved from {before:g} to "
                            f"{after:g} seconds to keep a whole word."
                        )
            limited = window is not None or clean is not None
            if limited:
                speech = _words_in_window(speech, begin, end)
            lengths.append(end - begin)
            spoken = _words_in_window(words, begin, end) if limited else words
            opening_words = spoken if window is not None else speech
            if not measured and opening_words:
                first_word = opening_words[0]["start"] - begin
            last_word = assembly.last_word_end(spoken)
            if spoken and not assembly.usable_last_word(last_word, held):
                warnings.append(
                    (
                        notices.CLOSING_SILENCE_NOT_CUT,
                        f"Scene {scene.number}'s clip plays to its "
                        f"{'window end' if window is not None else 'end'}: its transcript's last "
                        f"word has no usable time ({spoken[-1].get('end')!r} in a {held:g} s "
                        "clip), so any silence after the line is kept.",
                    )
                )
            timed.append(speech)
        else:
            wanted = end - begin if window is not None else silent_scene_seconds(scene)
            lengths.append(min(wanted, end - begin if clean is not None else held))
            if held < wanted:
                warnings.append(
                    (
                        notices.CLIP_SHORTER_THAN_PLANNED,
                        f"Scene {scene.number}'s clip lasts {held:g} seconds, shorter than "
                        f"the {wanted:g} seconds planned, so the ad is that much shorter.",
                    )
                )
            words, last_word = [], None
            timed.append([])
        spoken_ends.append(end if sound else None)
        frame = None
        if window is not None or clean is not None:
            assert clip is not None
            opening = assembly.opening_silence(first_word, lengths[0]) if not measured else 0.0
            frame = _first_window_frame(clip, begin + opening, end)
        source_frames.append(frame)
        clip_starts.append(begin)
        measured.append(
            (scene, clip.pk if clip is not None else None, (clean[1] if clean else held) - begin)
        )
        heard.append(words)
        last_words.append(None if keep_end else last_word)

    music_timing = None
    beat_cuts: tuple[int, ...] = ()
    no_footage = [part.clip is None for part in scenes]
    align_with_words = bool(page) or any(no_footage)
    fixed = [text_only or sound for text_only, sound in zip(no_footage, sounded, strict=True)]
    opening = assembly.opening_silence(first_word, lengths[0])
    end_card_seconds = page["end_card_seconds"] if page else END_CARD_SECONDS
    repeat_music = assembly.music_can_repeat(has_words_layer=bool(page), has_speech=any(sounded))
    # Beats are read only as far as the ad can reach, never the whole song.
    beat_room = 0.0 if repeat_music else MUSIC_BEAT_ROOM_SECONDS
    opening_beats: list[float] | None = None
    if music is not None and not all(fixed):
        basis = "selected" if any(windows) else "planned"
        held_lengths = [row[2] for row in measured]
        found = music_beats(
            music,
            through=sum(held_lengths) + end_card_seconds + beat_room,
            repeat=repeat_music,
        )
        music_timing = found.timing
        if found.times is None:
            warnings.append(
                (
                    notices.BEATS_NOT_FOUND,
                    f"{found.missing.capitalize()}, so the ad is cut at the {basis} scene lengths.",
                )
            )
        else:
            opening_beats = found.times
            playable_from = [
                max(
                    assembly.minimum_film_seconds(opening=index == 0),
                    frame - start + 0.001 if frame is not None else 0.0,
                )
                for index, (frame, start) in enumerate(zip(source_frames, clip_starts, strict=True))
            ]
            beat_moment = None
            for index, (scene, clip_id, held) in enumerate(measured):
                if scene.pk != job.key_moment_id or clip_id is None or fixed[index]:
                    continue
                if moment := clip_time_range(scene.key_moment_seconds, clip_id):
                    start = clip_starts[index]
                    before = held - moment[1] if keep_ends[index] else max(0.0, moment[0] - start)
                    playable_from[index] = max(
                        playable_from[index], before + key_moment.kept_seconds(moment) - 1e-9
                    )
                    beat_moment = index, moment
                    break

            def allows_key_cut(position: int, start: float, end: float) -> bool:
                if beat_moment is None or position != beat_moment[0]:
                    return True
                fitted_length = round(end - start, 3)
                scene, _, held = measured[position]
                begin = (
                    max(0.0, held - fitted_length) if keep_ends[position] else clip_starts[position]
                )
                clip_end = round(begin + fitted_length, 3)
                if (limit := clip_end_limits[position]) is not None:
                    clip_end = min(clip_end, limit)
                return not key_moment.window_problem(
                    scene.number,
                    beat_moment[1],
                    (begin, clip_end),
                    ad_range=(start, round(start + clip_end - begin, 3)),
                    text_on_timeline=align_with_words,
                )

            played_lengths = lengths.copy()
            for index, sound in enumerate(sounded):
                if sound:
                    start, end = assembly.spoken_clip_bounds(
                        clip_starts[index],
                        lengths[index],
                        opening if index == 0 else 0.0,
                        last_words[index],
                    )
                    played_lengths[index] = round(end - start, 3)
            fitted, off_beat = on_the_beat(
                played_lengths,
                held_lengths,
                found.times,
                playable_from,
                fixed=fixed,
                allows_cut=allows_key_cut if beat_moment is not None else None,
            )
            beat_cuts = tuple(
                scene.number
                for index, (scene, _, _) in enumerate(measured)
                if not fixed[index] and index not in off_beat
            )
            for index, fitted_length in enumerate(fitted):
                if not fixed[index]:
                    lengths[index] = fitted_length
            if off_beat:
                numbers = ", ".join(str(measured[position][0].number) for position in off_beat)
                warnings.append(
                    (
                        notices.BEATS_NOT_FOUND,
                        f"No beat of the music fell within scene {numbers}'s clip after the cut "
                        f"before, so it is cut at its {basis} length, off the beat.",
                    )
                )
    # Pick the tail only after beat fitting, so the chosen ending survives a shorter cut.
    for index, (_, _, held) in enumerate(measured):
        if keep_ends[index]:
            clip_starts[index] = max(0.0, held - lengths[index])
    # Only a spoken opening trims its lead-in beyond the selected clip start.
    placed = assembly.planned_cuts(
        [
            (scene.number, clip, length, "" if page or clip is None else scene.overlay)
            for (scene, clip, _), length in zip(measured, lengths, strict=True)
        ],
        opening_cut=opening,
        last_words=last_words,
        sounded=sounded,
        clip_starts=clip_starts,
        clip_end_limits=clip_end_limits,
    )
    for index, (cut, part) in enumerate(zip(placed, scenes, strict=True)):
        if part.clip is None:
            continue
        window = windows[index]
        planned = part.scene.seconds
        played = round(cut.end - cut.start, 3)
        short = planned is not None and planned - played > 0.5 + 1e-9
        moved = window is not None and not _same_cut_window((cut.clip_start, cut.clip_end), window)
        if not (short or moved):
            continue
        changes = adjustments[index]
        if index == 0 and opening > 0 and first_word is not None:
            changes.append(
                f"Scene {cut.scene}'s cut starts just before its first word at "
                f"clip second {clip_starts[0] + first_word:g}."
            )
        spoken_end = spoken_ends[index]
        if spoken_end is not None and round(cut.clip_end, 3) < round(spoken_end, 3):
            changes.append(
                f"Scene {cut.scene}'s cut ends {assembly.AFTER_LAST_WORD_SECONDS:g} seconds "
                "after its last word."
            )
        if cut.scene in beat_cuts:
            changes.append(f"Scene {cut.scene}'s cut ends on a music beat.")
        if short and planned is not None:
            reason = ""
            if clip_end_limits[index] is not None and planned - measured[index][2] > 0.5 + 1e-9:
                reason = " to stay within its clean seconds"
            elif not changes:
                if window is not None:
                    reason = " because of its selected window"
                else:
                    reason = " because that is all the clip holds"
            changes.append(
                f"Scene {cut.scene} plays {played:g} seconds of its {planned:g} planned "
                f"seconds{reason}."
            )
    for cut, frame, part in zip(placed, source_frames, scenes, strict=True):
        if frame is None:
            continue
        clip = part.clip
        assert clip is not None and clip.seconds is not None
        length = f"Scene {cut.scene}'s clip is {clip.seconds:g} seconds long."
        if assembly.output_frames(cut.start, cut.end, text_on_timeline=align_with_words) <= 0:
            raise assembly.InvalidCutWindow(
                f"{length} Choose a window long enough for at least one frame of the ad."
            )
        if frame >= cut.clip_end:
            raise assembly.InvalidCutWindow(
                f"{length} There is no video frame in that cut. Choose a wider window."
            )
    captions = assembly.captions(placed, timed)
    ending: MusicJoin | NoEnding | None = None
    if music is not None:
        if all(fixed):
            opening_beats = music_beats(
                music,
                through=sum(row[2] for row in measured) + end_card_seconds + beat_room,
                repeat=repeat_music,
            ).times
        card_start = placed[-1].end
        ending = music_join(
            music,
            Placement(
                card_start=card_start,
                ad_seconds=round(card_start + end_card_seconds, 3),
                opening_beats=opening_beats,
                cuts=[cut.start for cut in placed[1:]],
                speech=assembly.speech_times(placed, captions, sounded=sounded, heard=heard),
            ),
        )
        if isinstance(ending, NoEnding):
            warnings.append(
                (
                    notices.MUSIC_ENDING_NOT_FOUND,
                    "The music fades out at the ad's end instead of ending on its song's own "
                    f"final hit: {ending.why}.",
                )
            )
    return AdTimeline(
        placed,
        captions,
        heard,
        warnings,
        windows,
        [" ".join(changes) for changes in adjustments if changes],
        music_timing=music_timing,
        repeat_music=repeat_music,
        beat_cuts=beat_cuts,
        end_card_seconds=end_card_seconds,
        ending=ending,
    )


def assemble_ad(
    job: Job,
    scenes: list[SceneCut],
    music: ProducedItem,
    timeline: AdTimeline,
    *,
    music_mix: MusicMix = DEFAULT_MUSIC_MIX,
) -> ProducedItem:
    """Render the ad's cuts, captions, overlays, music and end card as its next version."""
    page = job.words_page
    # ffmpeg reads and writes files on this machine, and the clips are in the file store.
    with tempfile.TemporaryDirectory() as folder:
        layer = None
        if page:
            layer = assembly.WordsLayer(
                ad_words.layer_for(job, timeline, Path(folder) / "words.mov"),
                timeline.seconds,
            )
        for kind, text in timeline.notices:
            post_notice(job, kind, text, Message.Level.PROBLEM)
        parts = []
        for part, cut in zip(scenes, timeline.cuts, strict=True):
            path = None
            if part.clip is not None:
                path = Path(folder) / f"scene-{cut.scene}.mp4"
                path.write_bytes(file_store.read(part.clip.file))
            parts.append((path, cut))
        under = Path(folder) / "music"
        under.write_bytes(file_store.read(music.file))
        ad = Path(folder) / "ad.mp4"
        end_card = None
        on_the_card = None
        if page:
            card_record = {
                "start": timeline.end_card_start,
                "end": timeline.seconds,
                "words_page": page["layer"],
            }
        else:
            card = end_card_parts(job)
            drawable, pictures = _end_card_pictures(job, card)
            end_card = assembly.EndCard(drawable, timeline.end_card_start, timeline.seconds)
            on_the_card = Path(folder) / "end-card.png"
            on_the_card.write_bytes(assembly.end_card_picture(drawable, pictures))
            card_record = end_card_record(end_card, card)
        loudness_problems: list[str] = []
        repeated_from = assembly.join(
            parts,
            ad,
            music=under,
            drawn=timeline.captions,
            heard=timeline.heard,
            end_card=end_card,
            card_picture=on_the_card,
            words_layer=layer,
            music_mix=music_mix,
            music_timing=timeline.music_timing,
            music_ending=timeline.music_join,
            loudness_problem=loudness_problems.append,
        )
        for problem in loudness_problems:
            post_notice(job, notices.AD_LOUDNESS_NOT_MEASURED, problem, Message.Level.PROBLEM)
        file = file_store.save("ad.mp4", ad.read_bytes())
    last = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).aggregate(last=Max("version"))
    made = ProducedItem.objects.create(
        job=job,
        kind=ProducedItem.Kind.FINISHED_AD,
        version=(last["last"] or 0) + 1,
        file=file,
        made_from=music,
        seconds=timeline.seconds,
        cuts=timeline.records(),
        captions=[asdict(caption) for caption in timeline.captions],
        end_card=card_record,
        music_mix=music_mix.record(),
        music_beat_cuts=list(timeline.beat_cuts),
        music_ending=timeline.ending_record(),
        audio_mastering_attempted=True,
    )
    if page is None and job.scenes.exclude(on_screen="").exists():
        post_notice(
            job,
            notices.WORDS_PAGE_MISSING,
            "Joined an on-screen scene plan without a words page. The ad used the scene "
            "overlays and end card from parts.",
            Message.Level.PROBLEM,
        )
    if repeated_from is not None:
        post_notice(
            job,
            notices.MUSIC_REPEATED_FOR_AD,
            f"The saved music lasts {repeated_from:g} seconds. It was repeated to cover "
            f"all {timeline.seconds:g} seconds through the end card.",
            Message.Level.PROBLEM,
        )
    return made


def end_card_parts(job: Job, *, say: bool = True) -> CardParts:
    """The end card `job`'s ad ends on now (spec #783): the parts kept on the job, or, before
    anything set them, the card made from what the app knows: the product photo
    (end_card_photo), the product's name as the headline, the plan's end card price and line,
    and the product link's website as the shop line, in near-black."""
    if job.end_card:
        return CardParts.model_validate(job.end_card)
    photo = end_card_photo(job, say=say)
    return CardParts.of(
        {
            PartKind.PHOTO: {"file": photo.file if photo is not None else ""},
            PartKind.HEADLINE: {"text": product_card.card_of(job).name},
            PartKind.PRICE: {"text": job.end_card_price},
            PartKind.SMALL_LINE: {"text": job.end_card_line},
            PartKind.SHOP_LINE: {"text": assembly.website_of(job.product.product_url)},
        }
    )


def _end_card_pictures(job: Job, card: CardParts) -> tuple[CardParts, dict[str, bytes]]:
    """The card as it can be drawn, and its pictures by file key: a picture part whose file
    can't be read as a picture is left off the card, with a developer notice."""
    pictures: dict[str, bytes] = {}
    for part in card.drawn():
        if part.kind not in PICTURES or part.file in pictures:
            continue
        data = file_store.read(part.file)
        try:
            assembly.picture_of(data)
        except ValueError as unreadable:
            post_notice(
                job,
                notices.END_CARD_WITHOUT_PHOTO,
                f"The end card's {part.kind.replace('_', ' ')} couldn't be drawn ({unreadable}), "
                "so the ad ends on a card without it.",
                Message.Level.PROBLEM,
            )
            card = card.without_file(part.file)
        else:
            pictures[part.file] = data
    return card, pictures


# The end card is CARD_WIDTH (960 px) wide, and its photo may fill it. A crop whose
# longest side is under half that is blown up more than twice to fill it and looks soft, so
# it is not used (#789).
END_CARD_SMALLEST_CROP = assembly.CARD_WIDTH // 2


@dataclass(frozen=True)
class EndCardPhoto:
    """The picture an end card shows: its file in the file store, and what it is, as notices
    name it."""

    file: str
    named: str
    # The product option the photo shows (jobs.product_options); blank for no single one.
    option: str = ""


def end_card_photo(job: Job, *, say: bool = True) -> EndCardPhoto | None:
    """The product photo `job`'s end card shows large: the first in the ad's colour, preferring
    one of the product alone, with no stranger's face and not cut from a video; else the
    first photo with no stranger's face; else, when every photo shows one, a page photo
    cropped to the product with the face left out (`_cropped_to_the_product`). None, with a
    developer notice saying why, when there is none: the card is drawn without a photo. Only
    photos usable for the chosen product option (jobs.product_options)."""
    face_free = product_options.usable_photos(
        job, photos_for_ad(job).filter(has_face=False, from_video=None)
    )
    # Only a picture that passed the on-screen check: it is seen as itself. One that failed,
    # or was never checked because it isn't in the library, is left out.
    usable = face_free.filter(
        file__in=on_screen_check.passing_files(job, face_free.values_list("file", flat=True))
    )
    left_out = face_free.count() - usable.count()
    photo = (
        usable.filter(shows_product_colour=True).order_by("-alone", "position").first()
        or usable.order_by("position").first()
    )
    if photo is not None:
        return EndCardPhoto(photo.file, f"Product photo {photo.position}", photo.option)
    cropped, not_cropped = _cropped_to_the_product(job, say=say)
    if cropped is not None or not say:
        return cropped
    post_notice(
        job,
        notices.END_CARD_WITHOUT_PHOTO,
        "No product photo without a stranger's face"
        + (f" ({left_out} failed or missed the on-screen check)" if left_out else "")
        + " could go on the end card, and none could "
        f"be cropped to the product without one ({'; '.join(not_cropped)}), so the ad ends on "
        "a card with the product's name, line, price and website but no photo.",
        Message.Level.PROBLEM,
    )
    return None


def _cropped_to_the_product(job: Job, *, say: bool = True) -> tuple[EndCardPhoto | None, list[str]]:
    """The end card's photo when every product photo shows a stranger's face (#789): the
    first page photo, those in the ad's colour first, whose true crop at the side picker's
    box around the product (asked now unless its answer is kept) is at least
    END_CARD_SMALLEST_CROP on its longest side and shows no face by its own face note. A
    frame of a video is never cropped. With why each photo tried couldn't be used."""
    faced = product_options.usable_photos(
        job, photos_for_ad(job).filter(has_face=True, from_video=None)
    ).order_by("-shows_product_colour", "position")
    on_the_page = [
        (photo, item)
        for photo in faced
        if (item := library_items.in_the_library(job, library.PagePhoto(photo=photo.position)))
        is not None
    ]
    if not on_the_page:
        return None, ["no page photo to crop"]
    answer = side_photos.answer_of(job)
    if answer is None:
        return None, ["the side picker, which boxes the product in the page photos, failed"]
    not_cropped: list[str] = []
    for photo, item in on_the_page:
        named = f"product photo {photo.position}"
        box = side_photos.box_of(answer, item.number)
        made = side_photos.true_crop(job, item, box)
        if made == side_photos.NO_BOX or box is None:
            not_cropped.append(f"{named}: the side picker gave no box around the product")
            continue
        if made != side_photos.TOO_SMALL and made.number == item.number:
            # The box fills the photo, so its crop is the photo itself, face and all.
            not_cropped.append(f"{named}: the product fills it, so a crop keeps the face")
            continue
        if made == side_photos.TOO_SMALL or _longest_side(made.file) < END_CARD_SMALLEST_CROP:
            not_cropped.append(
                f"{named}: its crop is too small to look sharp (under "
                f"{END_CARD_SMALLEST_CROP} px on its longest side)"
            )
            continue
        if note_face(
            job, f"{photo.source_url or photo.file} cropped to {box.model_dump()}", made.file
        ):
            not_cropped.append(f"{named}: its crop still shows a face")
            continue
        if made.file not in on_screen_check.passing_files(job, [made.file]):
            not_cropped.append(f"{named}: its crop failed the on-screen check")
            continue
        if say:
            tried = f" ({'; '.join(not_cropped)})" if not_cropped else ""
            post_notice(
                job,
                notices.END_CARD_PHOTO_CROPPED,
                "No product photo without a stranger's face passed the on-screen check, so the "
                f"end card shows {named} cropped to the product with no face in it{tried}.",
                Message.Level.INFO,
            )
        return EndCardPhoto(made.file, f"A crop of {named}", photo.option), not_cropped
    return None, not_cropped


def _longest_side(key: str) -> int:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return max(picture.size)


def end_card_record(card: assembly.EndCard, kept: CardParts) -> dict[str, Any]:
    """The end card as a finished ad keeps it: when it starts and ends, the file of the photo
    it drew (blank for none), and the whole card it was drawn from, `kept`, which the next
    join compares to tell whether anything on it changed."""
    photo = card.card.part(PartKind.PHOTO)
    return {
        "start": card.start,
        "end": card.end,
        "file": photo.file if photo is not None and photo.drawn else "",
        "card": kept.record(),
    }


def _next_version(scene: Scene, kind: ProducedItem.Kind) -> int:
    last = scene.produced.filter(kind=kind).aggregate(last=Max("version"))["last"]
    return (last or 0) + 1


def latest(job: Job, kind: ProducedItem.Kind) -> ProducedItem | None:
    """The job's latest version of `kind`, if it has one."""
    return job.produced.filter(kind=kind).order_by("version").last()


def _conversation(
    job: Job,
    *,
    until: datetime | None = None,
    skip_attachment_only_agent_messages: bool = False,
    for_fact_check: bool = False,
) -> list[ChatMessage]:
    """What the user and the producer have said, for the models that plan and check the ad
    and plan its scenes: all of it, or what was said by `until`. Facts may come from the
    user's words; the producer's show what the user was answering. Notices are code's
    words to the user, not the producer's, and are left out. So is the page the user pasted
    in the page panel: it is the page text, checked as the page, not their words."""
    if job.session is None:
        # A job started before sessions existed has no conversation.
        return []
    said = waiting_messages.read_for_check(job.session, until=until)
    if skip_attachment_only_agent_messages:
        # Showing the joined ad supplies no evidence for checking its words.
        said = [message for message in said if message.role != Message.Role.AGENT or message.text]
    conversation = []
    for message in said:
        owner = message.role == Message.Role.USER
        if for_fact_check and (card := message.answers_plan_card) is not None:
            if not owner:
                # A receipt repeats the Producer's proposed idea, which cannot support claims.
                continue
            # Import here because the card uses the Producer's tools, which use work.
            from agents.plan_card import owner_answer_for_facts

            text = owner_answer_for_facts(card)
            if not text:
                continue
        else:
            text = messages.as_read(message)
        conversation.append(ChatMessage(by="user" if owner else "producer", text=text))
    return conversation
