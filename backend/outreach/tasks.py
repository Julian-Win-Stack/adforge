"""The outreach's work in the background."""

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from celery import shared_task

from jobs.job_locks import try_one_at_a_time

from . import (
    automatic_ads,
    automatic_follow_up,
    automatic_reply,
    draft_writing,
    drafts,
    instantly,
    mailboxes,
    shop_links,
    sorting,
    wrong_links,
)
from .models import OutreachMessage, OutreachThread, ShopLink

logger = logging.getLogger(__name__)

# Which Postgres advisory lock stands for "one check of a mailbox at a time".
_CHECK_LOCK = 2017
# The same for "one sorting of a message at a time".
_SORT_LOCK = 20191
# Work not begun by the next check is dropped: that check queues it again.
_UNTIL_NEXT_CHECK = 30
# "One look over the drafts at a time" and "one writing of a draft at a time".
_DRAFTS_LOCK = 2020
_WRITE_LOCK = 20201
# "One search for a link's product at a time": it costs money, and two drafts can ask for it.
_SEARCH_LOCK = 20202
# "One look at the ads to start by themselves at a time", and the same for each one under way.
_START_ADS_LOCK = 20203
_LOOK_AFTER_LOCK = 20204
# "One round of automatic follow-ups at a time".
_FOLLOW_UPS_LOCK = 20206
# "One look through Julian's emails for another shop's link at a time".
_WRONG_LINKS_LOCK = 20205
# The worker makes the ads too, so many drafts at once wait for each other, not the ads for them.
_WRITTEN_AT_ONCE = 5
# The places for those: a writing holds one of them.
_WRITE_PLACE_LOCK = 20207


@shared_task
def check_mailboxes() -> None:
    """Every 30 seconds (adforge/settings.py:CELERY_BEAT_SCHEDULE): take in new emails. A
    failed check says so in the log and the next one makes up for it. Then sort and answer
    whatever still waits for it, look for links sent to the wrong shop, and bring the drafts on
    To send up to date."""
    try:
        if instantly.has_key():
            _check_instantly()
    finally:
        catch_wrong_links.apply_async(expires=_UNTIL_NEXT_CHECK)
        sort_and_answer_waiting()
        keep_drafts.apply_async(expires=_UNTIL_NEXT_CHECK)


@shared_task
def catch_wrong_links() -> None:
    """Tell Julian of each email of his that carries another shop's link (wrong_links.py)."""
    with try_one_at_a_time(_WRONG_LINKS_LOCK, "all") as ours:
        if ours:
            wrong_links.catch()


def _check_instantly() -> None:
    mailbox = mailboxes.instantly_mailbox()
    with try_one_at_a_time(_CHECK_LOCK, str(mailbox.pk)) as ours:
        if not ours:
            return
        # Read again inside the lock: the check before this one may have just moved on.
        mailbox.refresh_from_db()
        try:
            mailboxes.check(mailbox)
        except instantly.InstantlyError as error:
            logger.warning("Checking Instantly for new emails stopped: %s", error)


@shared_task
def take_in_instantly_email(email_id: str) -> None:
    """Instantly told us about a reply (outreach/connections.py:InstantlyReplies). If it can't
    be read now, the next check finds it."""
    try:
        instantly.take_in_email(mailboxes.instantly_mailbox(), email_id)
    except instantly.InstantlyError as error:
        logger.warning("Taking in an email Instantly told us about stopped: %s", error)
        return
    sort_and_answer_waiting()


def sort_and_answer_waiting() -> None:
    """Queue every shop's email that is not sorted yet, and every clear yes still due for its
    automatic reply."""
    unsorted = sorting.waiting()
    for waiting in (unsorted, automatic_reply.due()):
        # The newest first: a shop that wrote just now never waits behind old ones.
        for pk in waiting.order_by("-at").values_list("pk", flat=True):
            sort_and_answer.apply_async((pk,), expires=_UNTIL_NEXT_CHECK)


@shared_task
def sort_and_answer(message_id: int) -> None:
    """Sort one email from a shop, and when it is a clear yes send the automatic reply, if its
    rules allow it (automatic_reply.py)."""
    with try_one_at_a_time(_SORT_LOCK, str(message_id)) as ours:
        if not ours:
            return
        message = (
            OutreachMessage.objects.select_related("thread")
            .filter(pk=message_id, pile=OutreachThread.Pile.NOT_SORTED)
            .first()
        )
        if message is not None:
            sorting.sort(message)
        link = automatic_reply.answer(message_id)
    if link is not None:
        find_shop_link_product.delay(link.pk)
    if message is not None:
        keep_drafts.apply_async(expires=_UNTIL_NEXT_CHECK)


@shared_task
def keep_drafts() -> None:
    """Make the drafts on To send what they should be now (drafts.py), and have the ones that
    wait for their words written."""
    with try_one_at_a_time(_DRAFTS_LOCK, "all") as ours:
        if ours:
            drafts.keep()
    # Each one written starts the next (write_draft), so these only begin the writing, or begin it
    # again after a worker stopped. One that finds no free place ends at once.
    newest = drafts.due().order_by("-write_due_since", "-pk")
    for pk in newest.values_list("pk", flat=True)[:_WRITTEN_AT_ONCE]:
        write_draft.apply_async((pk,), expires=_UNTIL_NEXT_CHECK)


@shared_task
def write_draft(draft_id: int, tried: Sequence[int] = ()) -> None:
    """Write one draft (draft_writing.py), then have the next one written, so that five are being
    written until none wait. Each is a task of its own, so the work on the ads gets its turn in
    between. `tried` are the drafts this row of tasks already came to and that still wait: it
    doesn't try them again, or it could go on for ever."""
    link = None
    place = False
    try:
        with _place_to_write() as place:
            if place:
                with try_one_at_a_time(_WRITE_LOCK, str(draft_id)) as ours:
                    link = draft_writing.write(draft_id) if ours else None
    finally:
        if place:
            _write_next([*tried, draft_id])
    if link is not None:
        find_shop_link_product.delay(link.pk)


@contextmanager
def _place_to_write() -> Iterator[bool]:
    """Hold one of the places for a writing, or say there is none free."""
    for number in range(_WRITTEN_AT_ONCE):
        with try_one_at_a_time(_WRITE_PLACE_LOCK, str(number)) as free:
            if free:
                yield True
                return
    yield False


def _write_next(tried: list[int]) -> None:
    """Queue the newest draft that waits to be written and that nobody is writing."""
    tried = list(drafts.due().filter(pk__in=tried).values_list("pk", flat=True))
    newest = drafts.due().exclude(pk__in=tried).order_by("-write_due_since", "-pk")
    for pk in newest.values_list("pk", flat=True):
        with try_one_at_a_time(_WRITE_LOCK, str(pk)) as free:
            pass
        if free:
            write_draft.apply_async((pk, tried) if tried else (pk,), expires=_UNTIL_NEXT_CHECK)
            return


@shared_task
def find_shop_link_product(link_id: int) -> None:
    """Find the product's page for a shop's link. The link has already gone out; its page says
    "Finding your product…" until this is done."""
    with try_one_at_a_time(_SEARCH_LOCK, str(link_id)) as ours:
        if not ours:
            return
        looking = ShopLink.objects.filter(product_search=ShopLink.Search.LOOKING)
        link = looking.select_related("thread").filter(pk=link_id).first()
        if link is not None:
            shop_links.find_product(link)


@shared_task
def make_ads_by_itself() -> None:
    """Every 15 seconds (adforge/settings.py:CELERY_BEAT_SCHEDULE): look after the ads AdForge
    is making by itself, and start the ones that are due (automatic_ads.py)."""
    for pk in automatic_ads.unfinished().values_list("pk", flat=True):
        look_after_automatic_ad.apply_async((pk,), expires=15)
    with try_one_at_a_time(_START_ADS_LOCK, "all") as ours:
        to_search = automatic_ads.start_due() if ours else []
    for link_id in to_search:
        find_shop_link_product.apply_async((link_id,), expires=15)


@shared_task
def look_after_automatic_ad(ad_id: int) -> None:
    with try_one_at_a_time(_LOOK_AFTER_LOCK, str(ad_id)) as ours:
        if ours:
            automatic_ads.look_after(ad_id)


@shared_task
def send_follow_ups() -> None:
    """Every 5 minutes (adforge/settings.py:CELERY_BEAT_SCHEDULE): send the follow-ups that are
    due to silent shops (automatic_follow_up.py)."""
    with try_one_at_a_time(_FOLLOW_UPS_LOCK, "all") as ours:
        if ours:
            automatic_follow_up.send_due()


@shared_task
def retry_emails() -> None:
    """Every 10 minutes (adforge/settings.py:CELERY_BEAT_SCHEDULE): the emails no check could
    take in."""
    if not instantly.has_key():
        return
    try:
        instantly.try_again(mailboxes.instantly_mailbox())
    except instantly.InstantlyError as error:
        logger.warning("Trying Instantly's emails again stopped: %s", error)


@shared_task
def keep_instantly_telling_us() -> None:
    """Every 10 minutes (adforge/settings.py:CELERY_BEAT_SCHEDULE): see that Instantly still
    tells this machine about new replies."""
    if not instantly.has_key():
        return
    try:
        instantly.keep_webhook()
    except instantly.InstantlyError as error:
        logger.warning("Asking Instantly to tell us about replies stopped: %s", error)
