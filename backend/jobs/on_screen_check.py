"""The on-screen check (CONTEXT.md): would a shop show this library picture, as it is, in a paid
ad? One vision call per library picture, kept on its library item for every chat that uses the
product. The words page reports a failing picture when it draws it. Default end cards skip
failing pictures. A failing picture can start a shot or serve as a drawing reference.

- `check_soon(job)`: after library items are added, check every unchecked one in the background.
- `verdicts_for_files(job, files)`: the answer for each library item stored as one of `files`,
  checking one with no answer yet now. `passing_files` / `failing_files` narrow it.
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from functools import partial
from typing import Literal, get_args

from celery import shared_task
from django.db import transaction
from kombu.exceptions import OperationalError
from pydantic import BaseModel, Field, field_validator

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import (
    BlockedBySafetyFilter,
    Handoff,
    Image,
    ModelRequestFailed,
    UnusableReply,
)

from . import notices
from .models import Job, LibraryItem

logger = logging.getLogger(__name__)

PASSES = "yes"
FAILS = "no"
# Kept at the end of a passing picture's note when it shows the product's own screen or pages.
OWN_SCREEN_OR_PAGE = "It shows the product's own screen or pages."
PAGE_WORDS_SENT = 1500
COULD_NOT_CHECK = "It could not be checked, so it is treated as failing."

INSTRUCTIONS = """\
You look at one picture of a product, from a shop's page or library, before it is shown on \
screen in a paid video ad: full-screen in a scene or on the ad's closing card. Answer one \
question: would the shop show this exact picture, as it is, in that ad?

Look first, then answer:
- taken_by: who took it. A buyer's or reviewer's photo is a casual phone snapshot: home or \
everyday light, ordinary surroundings, unplanned framing, body parts cut off at odd places.
- problems: tick each one you plainly see.
- on_screen: yes only when the picture looks made to sell: the product is clear, sharp and \
well lit, and nothing on it would look amateur or cheap in a paid ad. A buyer's casual photo is \
no, even when it is pleasant: it looks amateur next to an ad's other shots. Any ticked problem \
is no unless it is slight. When unsure, no.
- reason: one short sentence a video maker reads, naming what decides it.

Judge only how the picture looks. Whether it shows the colour, size or variant the product's \
name says is checked elsewhere: a clean photo of another colour of the same product is yes. \
Words, a logo, a title or marks printed over a photo of the product, and a tight or awkward \
crop, are not problems here: the video maker sees the picture and decides. A picture that is \
not a photo of the product (a chart, a screenshot, or a card made only of text or information) \
is no. There is one exception.

It is a product that is itself used on a screen or on paper: software, an app, a \
site, a download, a pattern, a printable, the inside of a book or a course. product and \
page_words tell you what is sold. For such a product, a picture of its own screen or pages (what \
the buyer opens, reads, prints or follows) counts as a photo of the product, also when the shop \
set it on a card with a title:
- own_screen_or_page: yes for such a picture. No for every picture of a product with a body of \
its own, such as clothes, food, a tool or a device: its size chart, how-to steps or text card is \
about the product, not the product. No too for a card that only tells about the screen or paper \
product (its price, its benefits, how to choose a size) and shows none of its screens or pages.
- The exception only adds pictures. A photo or a collage of photos of what the buyer makes with \
the product, or of people using it, is judged by its look like any product photo: it is not no \
for showing none of the product's screens or pages.
- on_screen for a picture of its own screen or pages: yes when it is sharp and a viewer can make \
out what the screen or page is and read its main parts. Small print, diagrams and many parts on \
it are not problems. No when it is blurry, cut off so it makes no sense, or so small or crowded \
that nothing can be read."""

Problem = Literal[
    "dim or harsh light",
    "blurry or grainy",
    "product small or hard to see",
    "messy or distracting background",
    "screenshot, chart or text card",
]


class OnScreenHandoff(Handoff):
    # The product's name, so the model knows what the picture is meant to show.
    product: str
    # The start of the product page's own words, so it knows what the product is.
    page_words: str = ""


class OnScreenAnswer(BaseModel):
    taken_by: Literal["shop", "buyer", "unclear"] = Field(
        description="shop: a photo the shop made to sell (studio, styled, plain background, "
        "lifestyle shoot, edited product shot). buyer: a customer's or reviewer's casual phone "
        "photo. unclear: can't tell."
    )
    problems: list[Problem] = Field(description="Every problem plainly visible. Empty if none.")
    on_screen: Literal["yes", "no"] = Field(
        description="yes only when a shop would show this exact picture, as it is, full-screen "
        "or on the closing card of a paid video ad. Else no."
    )
    reason: str = Field(description="One short sentence in plain words: why.")
    # Answers saved before this question have none.
    own_screen_or_page: Literal["yes", "no"] = Field(
        default="no",
        description="yes only when the product is itself used on a screen or on paper and the "
        "picture shows its own screen or pages. Else no.",
    )

    @field_validator("problems", mode="before")
    @classmethod
    def _drop_retired_problems(cls, problems: object) -> object:
        # An answer saved before a problem was retired is replayed by `pay_once`; it still loads.
        if isinstance(problems, list):
            return [problem for problem in problems if problem in get_args(Problem)]
        return problems


@dataclass(frozen=True)
class Verdict:
    passes: bool
    reason: str


def verdicts_for_files(job: Job, files: Iterable[str]) -> dict[str, Verdict]:
    """The on-screen answer for each library item stored as one of `files`. An item not
    checked yet is checked now; one whose check fails counts as failing, and is not kept, so
    the next use asks again. A file that is no library item has no answer."""
    from .library import available_library

    wanted = set(files)
    items = available_library(job.product).filter(file__in=wanted).order_by("number")
    return {item.file: _verdict(job, item) for item in items}


def failing_files(job: Job, files: Iterable[str]) -> set[str]:
    """Which of `files` are library pictures that fail the on-screen check."""
    return {file for file, verdict in verdicts_for_files(job, files).items() if not verdict.passes}


def passing_files(job: Job, files: Iterable[str]) -> set[str]:
    """Which of `files` are library pictures that pass the on-screen check. A file with no
    library item, so no answer, is left out: only a picture that passed is shown."""
    return {file for file, verdict in verdicts_for_files(job, files).items() if verdict.passes}


def not_for_on_screen_use(reason: str) -> str:
    """What the Producer reads about a picture that failed the check."""
    return f"Not for on-screen use: {reason}"


def _verdict(job: Job, item: LibraryItem) -> Verdict:
    if item.on_screen in (PASSES, FAILS):
        return Verdict(item.on_screen == PASSES, item.on_screen_note)
    checked = check(job, item)
    if checked is None:
        return Verdict(False, COULD_NOT_CHECK)
    return checked


def check(job: Job, item: LibraryItem) -> Verdict | None:
    """Ask the model about `item`'s picture and keep the answer on it. None, with a failure
    notice, when the call fails."""
    try:
        answer = call_model(
            job=job,
            purpose="check_on_screen",
            instructions=INSTRUCTIONS,
            handoff=OnScreenHandoff(
                product=job.product.product_name or "the product",
                page_words=job.product.page_text[:PAGE_WORDS_SENT],
            ),
            output=OnScreenAnswer,
            images=[Image("Picture", item.file)],
            pay_once=True,
        )
    except (
        UnusableReply,
        OutsideServiceDown,
        UnreadableImage,
        BlockedBySafetyFilter,
        ModelRequestFailed,
    ) as error:
        logger.warning("Job %s: library item %s's on-screen check failed (%s)", job.pk, item, error)
        notices.post_notice(
            job.product,
            notices.ON_SCREEN_CHECK_FAILED,
            f"Library item {item.number}'s on-screen check failed ({error}). It counts as "
            "failing until a later check answers.",
            Message.Level.PROBLEM,
        )
        return None
    reason = answer.reason.strip()
    if answer.on_screen == PASSES and answer.own_screen_or_page == "yes":
        reason = f"{reason} {OWN_SCREEN_OR_PAGE}".strip()
    # Keep the first answer so the reason a tool gives stays consistent.
    if LibraryItem.objects.filter(pk=item.pk, on_screen="").update(
        on_screen=answer.on_screen, on_screen_note=reason
    ):
        return Verdict(answer.on_screen == PASSES, reason)
    kept = LibraryItem.objects.get(pk=item.pk)
    return Verdict(kept.on_screen == PASSES, kept.on_screen_note)


def check_soon(job: Job) -> None:
    """Check `job`'s unchecked library pictures in the background once this commits: one task
    for all the items added in the same transaction, as a page read adds them."""
    queued = partial(_dispatch, str(job.pk))
    connection = transaction.get_connection()
    if connection.in_atomic_block and any(
        isinstance(waiting, partial) and waiting == queued
        for _, waiting, _ in connection.run_on_commit
    ):
        return
    transaction.on_commit(queued, robust=True)


def _dispatch(job_id: str) -> None:
    try:
        check_unchecked.apply_async(args=(job_id,), retry=False)
    except (OperationalError, OSError) as error:
        # Each use checks an unchecked picture itself, so nothing is lost but time.
        logger.warning("Job %s: on-screen checks were not queued (%s)", job_id, error)
        job = Job.objects.select_related("product").filter(pk=job_id).first()
        if job is not None:
            notices.post_notice(
                job.product,
                notices.ON_SCREEN_CHECK_FAILED,
                f"The background on-screen checks were not queued ({error}). Each picture is "
                "checked when it is first shown instead.",
                Message.Level.PROBLEM,
            )


@shared_task
def check_unchecked(job_id: str) -> None:
    job = Job.objects.select_related("product").filter(pk=job_id).first()
    if job is None:
        return
    unchecked = job.product.library.filter(on_screen="")
    for pk in unchecked.order_by("number").values_list("pk", flat=True):
        # Each item is claimed while it is checked, so tasks running at once never pay twice.
        with transaction.atomic():
            item = unchecked.filter(pk=pk).select_for_update(skip_locked=True).first()
            if item is not None:
                check(job, item)
