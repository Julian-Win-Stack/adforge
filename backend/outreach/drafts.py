"""The emails to shops that wait on To send until Julian presses Send (ticket #2020, ADR 0057):
which ones there should be, his pick when more than one chat of a shop is ready, and what his
buttons do. Writing one is draft_writing.py's work.

Nothing tells a draft that its chat, its thread or its shop changed. Instead `keep` looks at
everything every half minute and right after a change, and makes the drafts what they should be
now. So a chat that was ready before this was built, or before its mailbox was connected, gets
its draft the same way as one marked just now."""

import json
import logging
import re
from collections.abc import Iterable
from contextlib import suppress
from datetime import datetime, timedelta
from uuid import UUID

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Exists, F, Max, OuterRef, Q, QuerySet
from django.utils import timezone

from adforge import monitoring
from chat.ad_links import newest_ad_files, shared_videos
from chat.models import Session
from chat.session_copy import running_steps
from chat.sharing import watch_link

from . import chats, letters, link_owners, mailboxes, shop_links, silence, sorting, writing
from .errors import MailboxDown, NotSent
from .models import (
    Draft,
    OutreachMessage,
    OutreachThread,
    ShopChat,
    ShopNote,
    WritingRules,
)

logger = logging.getLogger(__name__)

Kind = Draft.Kind
State = Draft.State
Sender = OutreachMessage.Sender

# A Send no worker reports back on for this long has died with its worker.
SENDS_FOR = timedelta(minutes=5)

# A scene step no worker took for this long is lost.
STEP_LOST_AFTER = timedelta(hours=1)

STOPPED = "AdForge stopped while sending this. Look in the thread before you send it again."
BEING_CHANGED = "This ad is being changed."
ADS_CHANGED = "The ads changed since you edited this."
SAID_NO = "This shop said no, so it gets no email."
NEWER_WAITS = "This shop has a newer email waiting."
EMAIL_WAITS = "Its email waits on To send."
WROTE_SINCE = "An email went to this shop since you edited this."


class Refused(Exception):
    """A button that can't do what it says now; the words say why, for Julian."""


# --- Which drafts there should be ---


def keep() -> None:
    """Make every waiting draft what it should be now."""
    shops = chats.Shops()
    threads = {
        *chats.waiting_threads(shops),
        *_unanswered(),
        *silence.due(),
        *Draft.objects.filter(state=State.WAITING).values_list("thread_id", flat=True),
        *_put_away_for_a_no(),
    }
    for thread_id in sorted(threads):
        try:
            keep_thread(thread_id, shops)
        except Exception as error:  # One shop's trouble never holds up the others.
            logger.exception("The drafts of outreach thread %s couldn't be kept", thread_id)
            monitoring.failed("drafts_not_kept", type(error).__name__, outreach_thread=thread_id)


def due() -> QuerySet[Draft]:
    """The drafts that wait to be written, or written again."""
    under_way = Q(send_began_at__isnull=False, send_problem="")
    return Draft.objects.filter(state=State.WAITING, write_due_since__isnull=False).exclude(
        under_way
    )


def keep_thread(thread_id: int, shops: chats.Shops | None = None) -> None:
    """Make this shop's waiting drafts what they should be now."""
    with transaction.atomic():
        thread = locked(thread_id)
        if thread is None:
            return
        waiting: dict[str, Draft] = {}
        held: dict[str, Draft] = {}
        for draft in thread.drafts.filter(state=State.WAITING):
            if draft.send_began_at:
                _settle(draft)
            if draft.state == State.WAITING:
                (held if draft.send_began_at else waiting)[draft.kind] = draft
        if said_no(thread):
            for draft in [*waiting.values(), *held.values()]:
                if not _under_way(draft):
                    draft.delete()
            thread.drafts.filter(state=State.PUT_AWAY).delete()
            return
        shops = shops or chats.Shops()
        if Kind.VIDEO_READY not in held:
            _keep_video(thread, waiting.get(Kind.VIDEO_READY), shops)
        if Kind.UNCLEAR_REPLY not in held:
            _keep_reply(thread, waiting.get(Kind.UNCLEAR_REPLY))
        if asked := waiting.get(Kind.ASKED_FOR):
            _keep_words(asked)
        if Kind.FOLLOW_UP not in held:
            _keep_follow_up(thread, waiting.get(Kind.FOLLOW_UP), shops)
        _keep_no_page(thread, waiting.get(Kind.NO_PAGE), shops)
        _keep_owed(thread, waiting.get(Kind.VIDEO_OWED), shops)


def locked(thread_id: int) -> OutreachThread | None:
    return (
        OutreachThread.objects.select_for_update(of=("self",))
        .select_related("mailbox")
        .filter(pk=thread_id)
        .first()
    )


def said_no(thread: OutreachThread) -> bool:
    """Whether the shop is never to be written to again, whichever thread it said so in."""
    return (
        thread.never_write
        or OutreachThread.objects.filter(
            shop_email__iexact=thread.shop_email, never_write=True
        ).exists()
    )


def _put_away_for_a_no() -> QuerySet[Draft, int]:
    """The threads with an email put away for a shop that said no since."""
    no = OutreachThread.objects.filter(
        shop_email__iexact=OuterRef("thread__shop_email"), never_write=True
    )
    return Draft.objects.filter(Exists(no), state=State.PUT_AWAY).values_list(
        "thread_id", flat=True
    )


def being_read(threads: QuerySet[OutreachThread]) -> bool:
    """Whether a shop's email in these threads is not sorted yet. It may be a no, or a ticket
    robot's, so nothing is decided until it is."""
    return OutreachMessage.objects.filter(
        thread__in=threads, sender=Sender.SHOP, pile=OutreachThread.Pile.NOT_SORTED
    ).exists()


def _this(thread: OutreachThread) -> QuerySet[OutreachThread]:
    return OutreachThread.objects.filter(pk=thread.pk)


def _keep_video(thread: OutreachThread, draft: Draft | None, shops: chats.Shops) -> None:
    found = chats.of_thread(thread, shops)
    counting = [one for one in found if one.counts]
    asked = {one.session.pk for one in counting}
    of_draft = {one.pk for one in draft.sessions.all()} if draft else set()
    if draft and of_draft == asked and (len(counting) > 1 or draft.picked):
        pass  # His pick, and nothing became ready since.
    elif len(counting) != 1 or newer_holding(found, counting[0]):
        # None, a question for Julian (to_ask), or an ad being made again.
        if draft:
            _take_off(draft)
        return
    elif draft and of_draft != asked:
        _take_off(draft)
        draft = None
    picked = draft is not None and draft.picked
    if draft and not draft.edited_at and _put_away(thread, asked):
        # Its chat came from another thread, whose email in his words was put away only since.
        draft.delete()
        draft = None
    if draft is None:
        draft = _start_video(thread, counting, picked=picked)
    files = [video.file for one in counting for video in one.videos]
    if files != [video["file"] for video in draft.videos]:
        _new_videos(draft, counting, files)
    else:
        _keep_words(draft)


def _keep_words(draft: Draft) -> None:
    """Have it written again when the thread moved on. Julian's own words stay, and wait for him
    to look when another email went to the shop."""
    if not draft.edited_at:
        _again_if_it_no_longer_fits(draft)
    elif not draft.problem and _julian_wrote_since(draft):
        draft.problem = WROTE_SINCE
        draft.save(update_fields=["problem"])


def _julian_wrote_since(draft: Draft) -> bool:
    seen = draft.last_message
    return seen is not None and (
        draft.thread.messages.filter(sender=Sender.JULIAN, at__gte=seen.at)
        .exclude(pk=seen.pk)
        .exists()
    )


def newer_holding(found: list[chats.Chat], one: chats.Chat) -> chats.Chat | None:
    """The newer chat of the same shop that keeps this one's ads from going: it is not ready
    itself, so the ad is being made again there. One already sent holds nothing back."""
    newer = found[: found.index(one)]
    return next((other for other in newer if not other.left_out and not other.sent), None)


def _take_off(draft: Draft) -> None:
    """Take a video email off To send. Julian's own words are never deleted: they are put away."""
    if draft.edited_at:
        draft.state = State.PUT_AWAY
        draft.save(update_fields=["state"])
    else:
        draft.delete()


def _start_video(thread: OutreachThread, chosen: list[chats.Chat], *, picked: bool) -> Draft:
    """The email with these chats' ads: the one in Julian's own words that was put away, as he
    left it (`keep` puts in the ads as they are now), else a new one to write."""
    if draft := _put_away(thread, {one.session.pk for one in chosen}):
        # Looked at before it changes threads: what he wrote in the old one counts too.
        if not draft.problem and _julian_wrote_since(draft):
            draft.problem = WROTE_SINCE
        draft.thread, draft.state, draft.picked = thread, State.WAITING, picked
        draft.save(update_fields=["thread", "state", "picked", "problem"])
        return draft
    draft = Draft.objects.create(
        thread=thread,
        kind=Kind.VIDEO_READY,
        picked=picked,
        videos=[{"file": video.file, "link": ""} for one in chosen for video in one.videos],
        write_due_since=timezone.now(),
    )
    draft.sessions.set([one.session for one in chosen])
    return draft


def _put_away(thread: OutreachThread, sessions: set[UUID]) -> Draft | None:
    """The newest email put away for exactly these chats, in any thread with the shop."""
    away = Draft.objects.filter(
        thread__in=silence.same_shop(thread), kind=Kind.VIDEO_READY, state=State.PUT_AWAY
    )
    return next(
        (
            draft
            for draft in away.order_by("-edited_at", "-pk").prefetch_related("sessions")
            if {one.pk for one in draft.sessions.all()} == sessions
        ),
        None,
    )


def _new_videos(draft: Draft, chosen: list[chats.Chat], files: list[str]) -> None:
    """An ad in the email was finished again, added or dropped. The same number of videos only
    changes their links in the text; another number changes its words, so it is written again.
    Words Julian changed himself stay, and wait for him to look."""
    if draft.text and draft.write_due_since is None:
        links = {video["file"]: video["link"] for video in with_links(chosen)}
        videos = [{"file": file, "link": links.get(file, "")} for file in files]
        old = [video["link"] for video in draft.videos]
        same_number = len(files) == len(old) and all(video["link"] for video in videos)
        if same_number and all(link and link in draft.text for link in old):
            # A video that stays keeps its place and the words beside it.
            stays = {
                video["link"]: links[video["file"]]
                for video in draft.videos
                if video["file"] in files
            }
            came = [video["link"] for video in videos if video["link"] not in stays.values()]
            gone = [link for link in old if link not in stays]
            new = stays | dict(zip(gone, came, strict=True))
            draft.text = re.sub(
                "|".join(map(re.escape, new)), lambda link: new[link[0]], draft.text
            )
        elif draft.edited_at:
            draft.problem = ADS_CHANGED
        else:
            videos = []
        if videos:
            draft.videos = videos
            draft.save(update_fields=["text", "videos", "problem"])
            return
    draft.videos = [{"file": file, "link": ""} for file in files]
    _write_again(draft)


def being_changed(waiting: Iterable[Draft]) -> set[int]:
    """The ids of the video emails whose ads are being changed: their chat is working, or made
    a newer video that `keep` has not put in yet. When a change fails or is paused the chat
    stops working, so nothing stays locked."""
    from agents.tasks import working_chats  # agents reads this app.

    of_draft = {
        draft: {one.pk for one in draft.sessions.all()}
        for draft in waiting
        if draft.kind == Kind.VIDEO_READY
    }
    chats_shown = Session.objects.filter(pk__in=set().union(*of_draft.values()))
    # A step may wait long for a free worker, and one whose worker died is failed only later.
    steps = running_steps(OuterRef("pk")).filter(seen_at__gt=timezone.now() - STEP_LOST_AFTER)
    working = {
        *working_chats(chats_shown).values_list("pk", flat=True),
        *chats_shown.filter(Exists(steps)).values_list("pk", flat=True),
    }
    newest = {file for files in newest_ad_files(chats_shown).values() for file in files}
    return {
        draft.pk
        for draft, sessions in of_draft.items()
        # `keep` leaves an email that may have gone as it is.
        if sessions & working
        or (not draft.send_began_at and any(one["file"] not in newest for one in draft.videos))
    }


def with_links(chosen: list[chats.Chat]) -> list[dict[str, str]]:
    """Each ad of these chats the shop hasn't been emailed, with its shared link, made now
    where there is none."""
    videos = []
    for one in chosen:
        note = getattr(one.session, "staff_note", None)
        by = one.session.owner or (note.updated_by if note else None)
        wanted = {video.file for video in one.videos}
        for shared in shared_videos(one.session, by):
            if shared.attachment.file in wanted:
                link = watch_link(settings.PUBLIC_APP_URL, shared)
                videos.append({"file": shared.attachment.file, "link": link})
    return videos


def _unanswered() -> QuerySet[OutreachThread, int]:
    """The threads whose reply that counts is anything else, with nothing from Julian since."""
    return (
        OutreachThread.objects.filter(pile=OutreachThread.Pile.OTHER, never_write=False)
        .annotate(
            said=Max("messages__at", filter=Q(messages__sender=Sender.SHOP)),
            wrote=Max("messages__at", filter=Q(messages__sender=Sender.JULIAN)),
        )
        .filter(Q(wrote=None) | Q(wrote__lt=F("said")))
        .values_list("pk", flat=True)
    )


def _keep_reply(thread: OutreachThread, draft: Draft | None) -> None:
    if being_read(_this(thread)):
        return
    reply = sorting.shown_replies([thread]).get(thread.pk)
    wanted = (
        reply is not None
        and reply.pile == OutreachThread.Pile.OTHER
        and not thread.messages.filter(sender=Sender.JULIAN, at__gt=reply.at).exists()
        and not letters.is_only_a_letter(reply)
    )
    # An email Julian asked for is written from the whole thread, so it answers this too.
    if _is_asked_for_instead(thread, draft):
        wanted = False
    if not wanted or reply is None:
        if draft:
            draft.delete()
    elif draft is None:
        skipped = thread.drafts.filter(
            kind=Kind.UNCLEAR_REPLY, state=State.SKIPPED, last_message__at__gte=reply.at
        )
        if not skipped.exists():
            Draft.objects.create(
                thread=thread, kind=Kind.UNCLEAR_REPLY, write_due_since=timezone.now()
            )
    elif not draft.edited_at:
        _again_if_it_no_longer_fits(draft)


def _keep_follow_up(thread: OutreachThread, draft: Draft | None, shops: chats.Shops) -> None:
    """The one follow-up to a video nobody answered for 3 days, for the shops that get none by
    itself (automatic_follow_up.py). Another video on its way to the shop comes first. An email of
    the shop that isn't sorted yet can be a robot's, so the draft stays until it is; `send`
    refuses it meanwhile."""
    if draft and being_read(silence.same_shop(thread)):
        return
    video = silence.unanswered_video(thread)
    if video is None or _waits(thread, Kind.VIDEO_READY) or _is_asked_for_instead(thread, draft):
        if draft:
            draft.delete()
    elif silence.goes_by_itself(video) and _is_done_with(thread, shops):
        if draft:
            draft.delete()
    elif draft is None:
        # One that couldn't go by itself comes here also when its mailbox can't be read, or the
        # shop would be dropped with nobody knowing. Send reads the thread first.
        if (
            silence.is_too_late_by_itself(video)
            if silence.goes_by_itself(video)
            else silence.is_followed(thread)
        ):
            Draft.objects.create(thread=thread, kind=Kind.FOLLOW_UP, write_due_since=timezone.now())
    elif not (draft.write_due_since or draft.edited_at or draft.problem):
        # The shop watched after it was written. Julian's own words stay his.
        if silence.wrong_with(draft.text, video):
            _write_again(draft)


def _is_done_with(thread: OutreachThread, shops: chats.Shops) -> bool:
    """Whether the shop wants no follow-up, or answered or got one at another of its addresses."""
    of_shop = OutreachThread.objects.filter(pk__in=shops.same_shop(thread))
    return bool(
        silence.wants_no_follow_up(of_shop)
        or silence.unanswered_video(thread, of_shop=of_shop) is None
    )


def _keep_owed(thread: OutreachThread, draft: Draft | None, shops: chats.Shops) -> None:
    """The reminder that a shop still waits for its video. It leaves once another row of the
    shop is here: its video's email, the question whose ads go in it, or a reply to answer."""
    owed = silence.is_owed(thread, shops) and not (
        _waits(thread, Kind.VIDEO_READY, Kind.UNCLEAR_REPLY, Kind.NO_PAGE)
        or is_asked_about(thread, shops)
    )
    if draft and not owed:
        draft.delete()
    elif owed and draft is None:
        Draft.objects.create(thread=thread, kind=Kind.VIDEO_OWED)


def _keep_no_page(thread: OutreachThread, draft: Draft | None, shops: chats.Shops) -> None:
    """That AdForge found no product to make the shop's ad for (automatic_ads.py makes the row).
    It leaves once the shop has its video, or a row with it, or made its own ad."""
    if draft is None:
        return
    of_shop = silence.same_shop(thread)
    if (
        _waits(thread, Kind.VIDEO_READY)
        or is_asked_about(thread, shops)
        or silence.video_was_emailed(of_shop)
        or silence.made_its_own(of_shop)
    ):
        draft.delete()


def is_asked_about(thread: OutreachThread, shops: chats.Shops) -> bool:
    """Whether Julian is asked which of the shop's ads go in its email (to_ask)."""
    return any(
        sum(one.counts for one in chats.of_thread(of_shop, shops)) > 1
        for of_shop in silence.same_shop(thread).select_related("mailbox")
    )


def _is_asked_for_instead(thread: OutreachThread, draft: Draft | None) -> bool:
    """Whether an email Julian asked for takes this draft's place. His own words are never lost
    to it."""
    return _waits(thread, Kind.ASKED_FOR) and not (draft and draft.edited_at)


def _waits(thread: OutreachThread, *kinds: Draft.Kind) -> bool:
    """Whether the shop has such a row, in this thread or another one with it."""
    return Draft.objects.filter(
        thread__in=silence.same_shop(thread), state=State.WAITING, kind__in=kinds
    ).exists()


def of_people(thread: OutreachThread) -> QuerySet[OutreachMessage]:
    """The thread's emails but the machine replies."""
    return thread.messages.exclude(pile=OutreachThread.Pile.MACHINE)


def newest_message(thread: OutreachThread) -> OutreachMessage | None:
    return of_people(thread).order_by("at", "pk").last()


def _again_if_it_no_longer_fits(draft: Draft) -> None:
    """A draft answers the thread as it was. After another email in it, it is written again,
    once that email is sorted: a machine's changes nothing. Also once the shop has waited so
    long that it should say sorry."""
    if draft.write_due_since or being_read(_this(draft.thread)):
        return
    if draft.last_message != newest_message(draft.thread) or draft.written_late != silence.is_late(
        draft
    ):
        _write_again(draft)


def _write_again(draft: Draft, *, afresh: bool = False, for_note: bool = False) -> None:
    """Have it written again: `for_note` from the text as it stands, else `afresh`. One already
    waiting to be written stays the way it was to be, unless it must be afresh. Words Julian
    changed still count as his after a note."""
    if afresh or draft.write_due_since is None:
        draft.changes_text = for_note and bool(draft.text)
        if not draft.changes_text:
            draft.edited_at = None
    draft.write_due_since = timezone.now()
    _clear_problems(draft)
    draft.save(
        update_fields=[
            "changes_text",
            "write_due_since",
            "edited_at",
            "problem",
            "send_problem",
            "videos",
        ]
    )


def _clear_problems(draft: Draft) -> None:
    """New words for the draft. That an earlier Send may have gone stays true all the same."""
    draft.problem = ""
    if not draft.send_began_at:
        draft.send_problem = ""


# --- His pick when more than one chat is ready ---


def to_ask(shops: chats.Shops) -> list[tuple[OutreachThread, list[chats.Chat]]]:
    """The shops with more than one chat ready and no draft: Julian picks whose ads go. Each
    with its chats, newest first."""
    drafted = Draft.objects.filter(state=State.WAITING, kind=Kind.VIDEO_READY)
    threads = OutreachThread.objects.select_related("mailbox").filter(
        pk__in=chats.waiting_threads(shops)
    )
    asked = []
    for thread in threads.exclude(pk__in=drafted.values("thread")):
        counting = [one for one in chats.of_thread(thread, shops) if one.counts]
        if len(counting) > 1 and not said_no(thread):
            asked.append((thread, counting))
    return asked


def pick(thread_id: int, chosen: Iterable[UUID], shown: Iterable[UUID]) -> None:
    """Julian picked whose ads go in this shop's email, out of the chats he was shown. None
    chosen skips the email."""
    picked, offered = set(chosen), set(shown)
    with transaction.atomic():
        thread = locked(thread_id)
        if thread is None or said_no(thread):
            raise Refused("This shop is no longer waiting.")
        found = chats.of_thread(thread, chats.Shops())
        counting = [one for one in found if one.counts]
        if {one.session.pk for one in counting} != offered or not picked <= offered:
            raise Refused("This shop's chats changed since you opened the page. Pick again.")
        if thread.drafts.filter(state=State.WAITING, kind=Kind.VIDEO_READY).exists():
            raise Refused("This shop's email is already waiting.")
        chats.leave_out(
            [one.session for one in counting if one.session.pk not in picked],
            ShopChat.LeftOut.NOT_PICKED if picked else ShopChat.LeftOut.SKIPPED,
        )
        if picked:
            _start_video(thread, [one for one in counting if one.session.pk in picked], picked=True)


# --- Edit, Skip, Write again, Send ---


def _waiting(draft_id: int) -> Draft:
    """The draft, locked with its thread, as Julian presses one of its buttons."""
    thread_id = Draft.objects.filter(pk=draft_id).values_list("thread_id", flat=True).first()
    if thread_id is not None and locked(thread_id) is not None:
        draft = Draft.objects.filter(pk=draft_id, state=State.WAITING).first()
        if draft is not None:
            if _under_way(draft):
                raise Refused("This email is being sent.")
            return draft
    raise Refused("This draft is no longer waiting.")


def _waiting_email(draft_id: int) -> Draft:
    draft = _waiting(draft_id)
    if draft.kind in Draft.WORDLESS:
        raise Refused("This shop has no email yet: make its ad first.")
    return draft


def edit(
    draft_id: int, text: str, *, shown: str, problem: str = "", basis: str | None = None
) -> str:
    """Julian's own words: they go as he wrote them, links and all, but another shop's start link
    keeps the email here (link_owners.problems). `shown`, `problem` and `basis` are the text he
    started from, the line under it and what it was written for (`basis_of`). A draft that is now
    for something else is not written over, or an ad finished meanwhile would never go. One that
    was only put in other words since, by a model or over the API, or waits to be, is his from
    now on (Julian, Dec 30 2026: his own words always win). Without `basis`, any other text
    counts as something else. Returns the draft's `basis` with his words in it."""
    text = text.replace("\r\n", "\n").replace("\x00", "").strip()
    if not text:
        raise Refused("The email is empty.")
    with transaction.atomic():
        draft = _waiting_email(draft_id)
        if basis is None:
            changed = draft.text != shown or draft.problem not in ("", problem)
        else:
            to_look_at = draft.problem in (ADS_CHANGED, WROTE_SINCE) and draft.problem != problem
            changed = basis != basis_of(draft) or to_look_at
        if changed and draft.edited_at and draft.text == text and not draft.problem:
            return basis_of(draft)  # Saved by a press whose answer never reached the page.
        if changed or not may_edit(draft, newest_message(draft.thread)):
            raise Refused(
                "This draft changed while you were editing, so yours is not saved. "
                "Copy your words, then press Cancel to see the new one."
            )
        # What a model is writing for it this moment is dropped (draft_writing.write).
        draft.write_due_since, draft.changes_text = None, False
        draft.text = text
        draft.edited_at = draft.written_at = timezone.now()
        _clear_problems(draft)
        draft.last_message = newest_message(draft.thread)
        draft.written_late = silence.is_late(draft)
        draft.save()
        return basis_of(draft)


def may_edit(draft: Draft, newest: OutreachMessage | None) -> bool:
    """Whether Julian's own words can take this draft's place now. `newest` is the thread's
    newest email. Not while it waits to be written because it was never written, its ads changed
    (their links are not made yet) or its thread moved on. Waiting for other words alone, as
    after his rules changed, a note, Write again or the hours passing, is no reason."""
    return draft.write_due_since is None or bool(
        draft.text
        and all(video["link"] for video in draft.videos)
        and draft.last_message == newest
        and _answers_its_message(draft)
    )


def _answers_its_message(draft: Draft) -> bool:
    """Whether its words came after the email it is marked as answering. A Skip marks a newer
    one, with the words from before it."""
    answered = draft.last_message
    return answered is None or (draft.written_at is not None and draft.written_at >= answered.at)


def basis_of(draft: Draft) -> str:
    """What this draft's words are for: its videos with their links, and the email it answers.
    The page gives it back with his words. A video has no link until the words with it are
    written, so words from before a new video never pass for the ones after. It doesn't say who
    wrote last: a script may change a draft while Julian has it open, and his Save wins over that
    too (Julian, Dec 30 2026). A script's basis is not looked at (to_send_api.DraftText),
    so it never writes over words it has not read."""
    videos = [[video["file"], video["link"]] for video in draft.videos]
    return json.dumps([videos, draft.last_message_id, _answers_its_message(draft)])


def skip(draft_id: int) -> None:
    """No email this time. The shop's next message, or Ready to send put on afresh, makes a
    new draft."""
    with transaction.atomic():
        draft = _waiting(draft_id)
        draft.state = State.SKIPPED
        # `write_due_since` stays, so that a draft not written yet is written after an Undo.
        # Words from before the thread's newest email are not for it: after an Undo they are
        # written again. The ones Julian changed stay, and say so if he wrote since.
        newest = newest_message(draft.thread)
        if draft.last_message != newest and draft.kind not in Draft.WORDLESS:
            if not draft.edited_at:
                draft.write_due_since = draft.write_due_since or timezone.now()
            elif not draft.problem and _julian_wrote_since(draft):
                draft.problem = WROTE_SINCE
        draft.last_message = newest
        draft.save(update_fields=["state", "last_message", "write_due_since", "problem"])
        chats.leave_out(list(draft.sessions.all()), ShopChat.LeftOut.SKIPPED)


def unskip(draft_id: int) -> None:
    """Undo a Skip: the draft waits again with the same words and videos."""
    with transaction.atomic():
        thread_id = Draft.objects.filter(pk=draft_id).values_list("thread_id", flat=True).first()
        thread = locked(thread_id) if thread_id is not None else None
        draft = Draft.objects.filter(pk=draft_id, state=State.SKIPPED).first()
        if thread is None or draft is None:
            raise Refused("This email is no longer skipped.")
        if said_no(thread):
            raise Refused(SAID_NO)
        if thread.drafts.filter(state=State.WAITING, kind=draft.kind).exists():
            raise Refused(NEWER_WAITS)
        draft.state = State.WAITING
        draft.save(update_fields=["state"])
        if draft.kind not in Draft.WORDLESS and not (draft.edited_at or draft.write_due_since):
            rules = writing.writing_rules(WritingRules.Kind(draft.kind))
            if draft.written_at and draft.written_at < rules.changed_at:
                _write_again(draft)
        chats.take_back(draft.sessions.values_list("pk", flat=True))


def unskip_pick(thread_id: int, shown: Iterable[UUID]) -> None:
    """Undo a Skip of the question whose ads go: these chats are asked about again."""
    with transaction.atomic():
        thread = locked(thread_id)
        if thread is None or said_no(thread):
            raise Refused("This shop is no longer waiting.")
        if thread.drafts.filter(state=State.WAITING, kind=Kind.VIDEO_READY).exists():
            raise Refused(NEWER_WAITS)
        offered = set(shown)
        its = {one.session.pk for one in chats.of_thread(thread, chats.Shops())}
        chats.take_back(offered & its)


def write_again(draft_id: int) -> None:
    """Have this draft written afresh, with the rules as they are now."""
    with transaction.atomic():
        _write_again(_waiting_email(draft_id), afresh=True)


def add_note(draft_id: int, text: str, by: User) -> None:
    """Julian told AdForge something about this draft's shop: keep it, and have the draft
    changed by it."""
    text = _note_words(text)
    with transaction.atomic():
        draft = _to_note_on(draft_id)
        ShopNote.objects.create(thread=draft.thread, text=text, by=by)
        _write_again(draft, for_note=True)


def remove_note(draft_id: int, note_id: int) -> None:
    """Take a note of this draft's shop away, and have the draft written without it."""
    with transaction.atomic():
        draft = _to_note_on(draft_id)
        of_shop = ShopNote.objects.filter(thread__in=silence.same_shop(draft.thread))
        if not of_shop.filter(pk=note_id).delete()[0]:
            raise Refused("This note was removed already.")
        _write_again(draft, afresh=True)


def ask_for(thread_id: int, text: str, by: User) -> None:
    """Julian says what an email to this shop should do: it is written, and waits on To send."""
    text = _note_words(text)
    with transaction.atomic():
        thread = locked(thread_id)
        if thread is None:
            raise OutreachThread.DoesNotExist
        if said_no(thread):
            raise Refused(SAID_NO)
        if email_waits(thread):
            raise Refused(EMAIL_WAITS)
        now = timezone.now()
        ShopNote.objects.create(thread=thread, text=text, by=by, at=now)
        Draft.objects.create(thread=thread, kind=Kind.ASKED_FOR, made_at=now, write_due_since=now)


def email_waits(thread: OutreachThread) -> bool:
    """Whether an email to this shop waits on To send, in this thread or another with it."""
    return _waits(thread, *(kind for kind in Kind if kind not in Draft.WORDLESS))


def _to_note_on(draft_id: int) -> Draft:
    draft = _waiting_email(draft_id)
    if draft.send_began_at:
        raise Refused("This email may have gone already. Look in the thread first.")
    return draft


def _note_words(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\x00", "").strip()
    if not text:
        raise Refused("The note is empty.")
    return text


def write_kinds_again(kinds: Iterable[str]) -> tuple[int, int]:
    """The rules for these kinds of email changed: have their waiting drafts written again, but
    the ones Julian edited, and the ones a Send holds: under way, or nobody knows if it went.
    Says how many are written again, and how many he edited were left."""
    again = left = 0
    with transaction.atomic():
        found = Draft.objects.filter(state=State.WAITING, kind__in=kinds).exclude(
            kind__in=Draft.WORDLESS
        )
        # Always in the same order, so that two at once never wait for each other.
        for draft_id in found.order_by("thread_id", "pk").values_list("pk", flat=True):
            with suppress(Refused):  # It was sent or skipped this moment.
                draft = _waiting_email(draft_id)
                if draft.send_began_at:
                    continue
                if draft.edited_at:
                    left += 1
                else:
                    _write_again(draft, afresh=True)
                    again += 1
    return again, left


def send(draft_id: int, shown: str, by: User, *, again: bool = False) -> None:
    """Send the draft in its thread, from the thread's mailbox, if it still says what Julian
    was `shown`. Marked before it goes, so two presses send it once. An email that may have
    gone already goes only `again`: he was asked, and said so."""
    thread = (
        OutreachThread.objects.select_related("mailbox")
        .filter(drafts=draft_id, drafts__state=State.WAITING)
        .first()
    )
    if thread is not None:
        # The shop may have said no, Julian have written by hand, or an ad been finished again,
        # a moment ago.
        _look_in(thread)
        keep_thread(thread.pk)
    with transaction.atomic():
        draft = _waiting_email(draft_id)
        _may_go(draft, shown, again)
        before = draft.send_began_at
        draft.send_began_at, draft.send_problem = timezone.now(), ""
        draft.sends = [*draft.sends, {"text": draft.text, "at": draft.send_began_at.isoformat()}]
        draft.save(update_fields=["send_began_at", "send_problem", "sends"])
    try:
        # Without `to` it would go to the shop's newest email, which can be a ticket robot's.
        answered = sorting.shown_replies([draft.thread]).get(draft.thread_id)
        mailboxes.reply(draft.thread, draft.text, to=answered)
    except NotSent as error:
        # This one surely didn't go, but one before it may have.
        if not error.may_have_gone:
            draft.send_began_at, draft.sends = before, draft.sends[:-1]
        draft.send_problem = unsure(error) if draft.send_began_at else str(error)
        draft.save(update_fields=["send_began_at", "send_problem", "sends"])
        raise Refused(draft.send_problem) from None
    except Exception:
        draft.send_problem = STOPPED
        draft.save(update_fields=["send_problem"])
        raise
    went(draft, draft.text, by)


def _look_in(thread: OutreachThread) -> None:
    """Take in what is new in the thread. What can't be read may be a no, so nothing goes."""
    try:
        mailboxes.refresh(thread)
    except Exception as error:
        # Only the mailbox's own words are sure to hold none of the shop's.
        why = str(error) if isinstance(error, MailboxDown) else ""
        logger.warning("Thread %s couldn't be read before a Send: %s", thread.pk, type(error))
        raise Refused(
            f"Nothing was sent: AdForge couldn't read the thread first. {why}".strip()
        ) from None


def _may_go(draft: Draft, shown: str, again: bool) -> None:
    if said_no(draft.thread):
        raise Refused(SAID_NO)
    if being_read(OutreachThread.objects.filter(shop_email__iexact=draft.thread.shop_email)):
        raise Refused("The shop just wrote. AdForge is reading it.")
    if draft.write_due_since:
        raise Refused("This draft is being written again.")
    if being_changed([draft]):
        raise Refused(BEING_CHANGED)
    # Read from the words each time: Julian's and his notes' links go as he typed them.
    if problem := draft.problem or link_owners.problems([(draft.thread, draft.text)])[0]:
        raise Refused(problem)
    quiet_for = silence.quiet_for(draft)
    if draft.kind == Kind.FOLLOW_UP and not silence.unanswered_video(draft.thread, quiet_for):
        raise Refused("This shop isn't silent any more. Look at the page again.")
    if draft.text != shown:
        raise Refused("This draft changed since you opened the page. Read it again.")
    if draft.send_began_at and not again:
        raise Refused(draft.send_problem)


def unsure(error: NotSent) -> str:
    return f"{error} Look in the thread before you send it again."[:300]


def went(draft: Draft, text: str, by: User | None) -> None:
    """The email with this text is in the thread: the draft is done, and its chats are Already
    sent."""
    from chat.notes import mark_sent

    with transaction.atomic():
        draft.state = State.SENT
        draft.text = text
        draft.sent_at = timezone.now()
        draft.send_problem = ""
        # He pressed Send on one that may not have gone by itself.
        draft.automatic = draft.automatic and by is None
        draft.save(update_fields=["state", "text", "sent_at", "send_problem", "automatic"])
        shop_links.went_out(draft.thread, text)
        for session in draft.sessions.all():
            mark_sent(session, by)


def _under_way(draft: Draft) -> bool:
    return draft.send_began_at is not None and not draft.send_problem


def _settle(draft: Draft) -> None:
    """Find out what became of a Send: one that turns up in the thread went after all, and one
    no worker reports back on stopped."""
    began = draft.send_began_at
    if began is None or (_under_way(draft) and timezone.now() < began + timedelta(minutes=1)):
        return
    for sent in draft.sends:
        since = datetime.fromisoformat(sent["at"]) - timedelta(minutes=2)
        wrote = draft.thread.messages.filter(sender=Sender.JULIAN, at__gte=since)
        if any(_flat(sent["text"]) in _flat(one.text) for one in wrote):
            went(draft, sent["text"], None)
            return
    if _under_way(draft) and timezone.now() > began + SENDS_FOR:
        stopped(draft)


def stopped(draft: Draft, why: str = STOPPED) -> None:
    """Nobody knows if this email went. It is not sent again by itself."""
    draft.send_problem = why
    draft.save(update_fields=["send_problem"])
    if draft.automatic:
        monitoring.failed(
            "automatic_follow_up_may_not_have_gone",
            "Look in the thread before writing to the shop.",
            outreach_draft=draft.pk,
        )


def _flat(text: str) -> str:
    return " ".join(text.split())
