"""Sorting each email a shop sends back into a pile (ticket #2019): one call to a small model
per email. The pile of a thread is the pile of its reply that counts, shown_replies()."""

import logging
from collections.abc import Iterable
from datetime import timedelta
from typing import Any, Literal

from django.db import transaction
from django.db.models import Case, Exists, OuterRef, QuerySet, Value, When
from django.utils import timezone
from pydantic import BaseModel

from adforge import monitoring
from gateway.gateway import call_model
from gateway.types import Handoff

from . import letters
from .models import EmailToRetry, OutreachMessage, OutreachThread

logger = logging.getLogger(__name__)

Pile = OutreachThread.Pile

PURPOSE = "sort_shop_reply"
# The newest message is on top, so what is cut is the end of the emails quoted below it.
READ = 4000
# How long an email cut short waits for the rest of its words. Then it is sorted on what is here.
PART_WAITS_FOR = timedelta(hours=1)
INSTRUCTIONS = """\
You sort one email that a shop sent back to Julian.

Julian emails shops an offer: he made a video ad of one of their products, and it ends "Reply \
yes and I'll send it over." You get the shop's reply. The newest message is at the top; older \
emails may be quoted below it.

Give two answers.

First, `pile`, exactly one word:

yes: a person at the shop plainly accepts and wants the video sent. Nothing else is needed from \
Julian first: no question he must answer, no condition, no other address or form he is told to \
use, they do not name or link a product for Julian to use, and they do not offer or ask \
anything that calls for an answer from him.

no: the shop declines, says it is not interested, or asks to be removed. A decline counts as \
"no" whoever wrote it, also a support assistant or an AI assistant answering for the shop.

machine: an automatic message that answers nothing about the offer. For example "we received \
your message", a ticket number, out of office, business hours, a survey about the support they \
gave, a newsletter, a discount, an account email.

other: anything else. For example a question, a request for more information about the tool, \
being told to write to another address or fill in a form, a yes that comes with a condition or \
a question, comments on a video they already received, an empty reply, or anything you are not \
sure about.

Rules:
- If the quoted older emails show Julian already sent the video or wrote again after his first \
offer, the reply is never "yes".
- Asking Julian to send the video, a sample or the link is a yes. Asking how the tool works or \
for more information is "other".
- A yes that also says they may try or look at the tool later, or that they will judge the \
quality, is still "yes": it asks nothing of Julian.
- In doubt between yes and other, answer other. In doubt between no and other, answer other.

Second, `wants_video`, true or false: does a person at the shop want to see or get the video \
Julian offers? It never changes the first answer: a yes that also offers or asks Julian something \
is "other" there, and true here.

- true for every "yes". Also true for an "other" where they accept the offer, say they are \
interested, or ask to see it or to be sent more about it, whatever else they add: a question, a \
condition, a product to use, an offer of their own.
- false for every "no" and "machine". Also false when they only ask who Julian is or how it works; \
when they only tell him to write to another address or team, or to fill in a form; when they only \
thank him politely, or say they will pass his message on or think about it; and when the quoted \
older emails show that Julian already sent a video or wrote again after his first offer.
- In doubt, answer false."""


class ShopReply(Handoff):
    subject: str
    email: str


class ReplyPile(BaseModel):
    pile: Literal["yes", "no", "machine", "other"]
    wants_video: bool


def sort(message: OutreachMessage) -> None:
    """Put a shop's email that is not sorted yet in its pile. A clear yes is then due for the
    automatic reply (automatic_reply.py), and any that wants the video for the shop's ad
    (automatic_ads.py). One that only gives the letter of an answer needs no model: it is
    anything else, and gets no draft (drafts.py)."""
    letter = letters.keep(message)
    only_a_letter = letter is not None and not letter.more
    pile, wants_video = (Pile.OTHER, False) if only_a_letter else _asked(message)
    now = timezone.now()
    with transaction.atomic():
        thread = OutreachThread.objects.select_for_update().get(pk=message.thread_id)
        # Staff may have put it in a pile while the model was asked: theirs stays.
        if OutreachMessage.objects.filter(pk=message.pk, pile=Pile.NOT_SORTED).update(
            pile=pile,
            answer_due_since=now if pile == Pile.YES else None,
            ad_due_since=now if wants_video else None,
        ):
            thread.never_write = thread.never_write or pile == Pile.NO
            _save(thread)


def waiting() -> QuerySet[OutreachMessage]:
    """The shops' emails to sort now. One that came with only a part of its words waits for the
    rest, for PART_WAITS_FOR."""
    return OutreachMessage.objects.filter(pile=Pile.NOT_SORTED).exclude(
        cut_short(since__gt=timezone.now() - PART_WAITS_FOR)
    )


def cut_short(**more: Any) -> Exists:
    """Whether we have only a part of an email's words: Instantly is still asked for it."""
    return Exists(
        EmailToRetry.objects.filter(
            mailbox=OuterRef("thread__mailbox"), external_id=OuterRef("external_id"), **more
        )
    )


def leave_to_julian(message: OutreachMessage) -> None:
    """A clear yes the automatic reply was refused for waits as anything else, unless staff
    just put it in a pile themselves."""
    move(message, Pile.OTHER, only_from=Pile.YES)


def move(message: OutreachMessage, pile: Pile, *, only_from: Pile | None = None) -> None:
    """Put a shop's email in another pile, as staff do. Moving to clear yes sends nothing.
    Moving a wrong no lifts the never-write mark, unless another email of the thread is a no.
    It never makes the shop's ad due (automatic_ads.py), but a no or a machine's ends that."""
    with transaction.atomic():
        thread = OutreachThread.objects.select_for_update().get(pk=message.thread_id)
        message.refresh_from_db()
        if only_from and message.pile != only_from:
            return
        was, message.pile, message.answer_due_since = message.pile, pile, None
        if pile in (Pile.NO, Pile.MACHINE):
            message.ad_due_since = None
        message.save(update_fields=["pile", "answer_due_since", "ad_due_since"])
        if pile == Pile.NO:
            thread.never_write = True
        elif was == Pile.NO:
            thread.never_write = thread.messages.filter(pile=Pile.NO).exists()
        _save(thread)


def _save(thread: OutreachThread) -> None:
    thread.pile = shown_replies([thread])[thread.pk].pile
    thread.save(update_fields=["pile", "never_write"])


def shown_replies(
    threads: Iterable[OutreachThread], *, no_first: bool = False
) -> dict[int, OutreachMessage]:
    """The reply that counts of each thread, by the thread's id: the shop's newest email that
    is no machine reply, else its newest. With `no_first`, a never-write thread gives the no
    that marked it: moving that one is what lifts the mark."""
    order = [When(pile=Pile.MACHINE, then=Value(2))]
    if no_first:
        order.append(When(pile=Pile.NO, thread__never_write=True, then=Value(0)))
    replies = (
        OutreachMessage.objects.filter(thread__in=threads, sender=OutreachMessage.Sender.SHOP)
        .annotate(order=Case(*order, default=Value(1)))
        .order_by("thread_id", "order", "-at", "-id")
        .distinct("thread_id")
    )
    return {reply.thread_id: reply for reply in replies}


def _asked(message: OutreachMessage) -> tuple[Pile, bool]:
    """The model's pile, and whether the shop wants the video. A clear yes always does, a no or
    a machine never. A failed or refused call is anything else, which waits for Julian."""
    try:
        answer = call_model(
            job=None,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS,
            handoff=ShopReply(
                subject=message.thread.subject, email=message.text[:READ] or "(empty)"
            ),
            output=ReplyPile,
        )
    except Exception as error:
        monitoring.failed("sort_shop_reply_failed", type(error).__name__)
        logger.warning("Outreach message %s couldn't be sorted", message.pk, exc_info=True)
        return Pile.OTHER, False
    pile = Pile(answer.pile)
    return pile, pile == Pile.YES or (pile == Pile.OTHER and answer.wants_video)
