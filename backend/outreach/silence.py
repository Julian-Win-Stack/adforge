"""The shops that wait on Julian because time passed (ticket #2021): one that didn't answer its
video for 3 days gets a follow-up, and one that said yes 2 days ago and has no video is owed it.
drafts.py keeps their rows on To send, and automatic_follow_up.py sends the follow-ups that go by
themselves; here is who is due, and what is known of them. Also how long a shop has waited for the
email Julian owes it, so that a late one says sorry."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.contrib.auth.models import User
from django.db.models import Exists, F, Max, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import Card
from activity import staff_looks, timeline
from activity.models import Row
from chat.models import Session, SharedVideo

from . import chats, letters
from .models import (
    AutomaticAd,
    Draft,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
)
from .newest_words import newest_words
from .shop_names import shop_domain
from .shop_records import ShopRecords, real_plays

FOLLOWS_UP_AFTER = timedelta(days=3)
# The follow-up that goes by itself (Julian, Dec 30 2026): so long after the shop first watched,
# or FOLLOWS_UP_AFTER when it didn't. One that couldn't go for GIVES_UP_AFTER waits on To send.
AFTER_WATCHING = timedelta(hours=2)
GIVES_UP_AFTER = timedelta(days=2)
OWED_AFTER = timedelta(days=2)
# A mailbox nobody could look into for this long may hold an answer we don't know of.
_LOOKED_WITHIN = timedelta(hours=1)

Kind = Draft.Kind
State = Draft.State
Sender = OutreachMessage.Sender
Pile = OutreachThread.Pile

# The rows whose Skip says that the shop gets no video.
_NO_VIDEO = (*Draft.WORDLESS, Kind.VIDEO_READY)

# How a video got to a shop: our shared link, or before there were any a file on Google Drive.
_VIDEO = r"/watch/[\w-]+|drive\.google\.com/[^\s?#>)]+|[^\s/]+\.mp4"


def due() -> set[int]:
    """The threads that may be due for either row: a wide net, read every half minute.
    `unanswered_video` and `owed_since` decide."""
    return set(maybe_silent()) | set(_maybe_owed())


def same_shop(thread: OutreachThread) -> QuerySet[OutreachThread]:
    """This thread and any other with the same shop: Julian can have written to it twice."""
    return OutreachThread.objects.filter(shop_email__iexact=thread.shop_email)


# --- No answer for 3 days ---


def maybe_silent(silent_for: timedelta = FOLLOWS_UP_AFTER) -> QuerySet[OutreachThread, int]:
    newest = (
        OutreachMessage.objects.filter(thread=OuterRef("pk"))
        .exclude(pile=Pile.MACHINE)
        .order_by("-at", "-pk")
    )
    done = Draft.objects.filter(thread=OuterRef("pk"), kind=Kind.FOLLOW_UP).exclude(
        state=State.WAITING
    )
    return (
        OutreachThread.objects.filter(~Exists(done), never_write=False)
        .annotate(
            last_by=Subquery(newest.values("sender")[:1]),
            last_at=Subquery(newest.values("at")[:1]),
            last_text=Subquery(newest.values("text")[:1]),
        )
        .filter(
            last_by=Sender.JULIAN,
            last_at__lte=timezone.now() - silent_for,
            last_text__iregex=_VIDEO,
        )
        .values_list("pk", flat=True)
    )


def unanswered_video(
    thread: OutreachThread,
    silent_for: timedelta = FOLLOWS_UP_AFTER,
    of_shop: QuerySet[OutreachThread] | None = None,
    records: ShopRecords | None = None,
) -> OutreachMessage | None:
    """Julian's email with the video, when the shop has been silent about it for so long and
    never got a follow-up. Anything he wrote after it was his follow-up, the same link again
    too. `of_shop` are the shop's threads, when more than those at the same address."""
    records = records or ShopRecords([thread], of_shop)
    emails = [email for email in records.emails(thread) if email.pile != Pile.MACHINE]
    video = emails[-1] if emails else None
    if (
        video is None
        or video.thread_id != thread.pk
        or video.sender != Sender.JULIAN
        or video.at > timezone.now() - silent_for
    ):
        return None
    earlier = [
        newest_words(email.text)
        for email in emails
        if email.sender == Sender.JULIAN and email.pk != video.pk
    ]
    if not _videos_in([newest_words(video.text)]) - _videos_in(earlier):
        return None
    if any(draft.kind == Kind.FOLLOW_UP for draft in records.done_drafts(thread)):
        return None
    # An answer under an earlier video is one too: the shop said what it thinks.
    videos = records.videos_in([newest_words(video.text), *earlier])
    return None if records.is_answered(videos) else video


def quiet_for(draft: Draft) -> timedelta:
    """How long a shop must have been silent for this follow-up to fit."""
    return AFTER_WATCHING if draft.automatic else FOLLOWS_UP_AFTER


def goes_by_itself(video: OutreachMessage) -> bool:
    """Whether the follow-up to this video email is one AdForge sends by itself: the switch was
    on when the email went, and this machine made the videos in it, so that it knows who watched
    or answered."""
    on_since = OutreachSettings.current().automatic_follow_ups_on_since
    if on_since is None or video.at <= on_since:
        return False
    return _links(video).count() == len(set(chats.watch_tokens(newest_words(video.text))))


def due_by_itself(video: OutreachMessage) -> tuple[datetime, bool]:
    """When the automatic follow-up to this email is due, and whether the shop watched."""
    seen = [row.at for row in _plays(_links(video)) if row.at >= video.at]
    if seen:
        return min(seen) + AFTER_WATCHING, True
    return video.at + FOLLOWS_UP_AFTER, False


def is_too_late_by_itself(video: OutreachMessage) -> bool:
    return timezone.now() > due_by_itself(video)[0] + GIVES_UP_AFTER


def wants_no_follow_up(shops: QuerySet[OutreachThread]) -> str:
    """Why the silent shop of these threads gets no follow-up at all, or ""."""
    if shops.filter(never_write=True).exists():
        return "the shop said no"
    if _followed_up_by_hand(shops):
        return "Julian already followed up in his own mailbox"
    if _came_to_the_app(shops):
        return "the shop came to the app"
    if _bounced(shops):
        return "its email bounced"
    return ""


def _followed_up_by_hand(shops: QuerySet[OutreachThread]) -> bool:
    """Whether Julian ever wrote lettered answers to the shop, or wrote again after a video it
    had not answered."""
    unanswered = False
    sent: set[str] = set()
    emails = OutreachMessage.objects.filter(thread__in=shops).exclude(pile=Pile.MACHINE)
    for email in emails.order_by("at", "pk"):
        if email.sender == Sender.SHOP:
            unanswered = False
            continue
        words = newest_words(email.text)
        new = _videos_in([words]) - sent
        if not new and (unanswered or letters.answers(words)):
            return True
        unanswered = unanswered or bool(new)
        sent |= new
    return False


def _came_to_the_app(shops: QuerySet[OutreachThread]) -> bool:
    """Whether the shop opened its link, or has an account or a card under its address or
    another at its own domain, or made an ad on its own site from any other address."""
    came = Q(opened_at__isnull=False) | Q(started_at__isnull=False) | Q(account__isnull=False)
    if ShopLink.objects.filter(came, thread__in=shops).exists():
        return True
    accounts, cards = Q(), Q()
    for email in {email.lower() for email in shops.values_list("shop_email", flat=True)}:
        accounts |= Q(username__iexact=email) | Q(email__iexact=email)
        cards |= Q(email__iexact=email)
        if domain := shop_domain(email):
            ending = f"@{domain}"
            accounts |= Q(username__iendswith=ending) | Q(email__iendswith=ending)
            cards |= Q(email__iendswith=ending)
    return (
        User.objects.filter(accounts).exists()
        or Card.objects.filter(cards).exists()
        or chats.of_shops_own(shops) is not None
    )


# What a mail server writes when an email didn't arrive.
_NOT_DELIVERED = (
    r"mailer-daemon|undeliver(?:ed|able)|delivery status notification|delivery has failed|"
    r"delivery to the following|(?:wasn['’]t|couldn['’]t be|could not be) delivered|"
    r"address (?:not|couldn['’]t be|could not be) found|recipient address rejected|user unknown|"
    r"mailbox (?:is )?(?:full|unavailable|not found)"
)


def _bounced(shops: QuerySet[OutreachThread]) -> bool:
    """Whether a machine said that the last email to the shop didn't arrive."""
    julians = OutreachMessage.objects.filter(thread__in=shops, sender=Sender.JULIAN)
    last = julians.aggregate(at=Max("at"))["at"]
    # Gmail's own "not delivered" is the one email with nobody to answer (gmail.py:_keep).
    from_gmail = Q(thread__mailbox__kind=Mailbox.Kind.GMAIL, answer_to="")
    return (
        OutreachMessage.objects.filter(
            from_gmail | Q(text__iregex=_NOT_DELIVERED),
            thread__in=shops,
            pile=Pile.MACHINE,
            at__gte=last,
        ).exists()
        if last
        else False
    )


def several_videos(shops: QuerySet[OutreachThread]) -> bool:
    """Whether the shop was emailed more than one video."""
    texts = OutreachMessage.objects.filter(thread__in=shops, sender=Sender.JULIAN).values_list(
        "text", flat=True
    )
    return len(_videos_in([newest_words(text) for text in texts])) > 1


def video_was_emailed(threads: QuerySet[OutreachThread]) -> bool:
    """Whether Julian ever sent a video in these threads."""
    return OutreachMessage.objects.filter(
        thread__in=threads, sender=Sender.JULIAN, text__iregex=_VIDEO
    ).exists()


def made_its_own(threads: QuerySet[OutreachThread]) -> bool:
    """Whether the shop of these threads started its own ad from its link."""
    return ShopLink.objects.filter(thread__in=threads, started_at__isnull=False).exists()


def _videos_in(texts: Iterable[str]) -> set[str]:
    return {found for text in texts for found in re.findall(_VIDEO, text, re.IGNORECASE)}


def is_followed(thread: OutreachThread, of_shop: QuerySet[OutreachThread] | None = None) -> bool:
    """Whether every mailbox the shop was written to from was looked into lately, so that no
    answer in one is news."""
    shops = same_shop(thread) if of_shop is None else of_shop
    looked = shops.values_list("mailbox__last_checked_at", flat=True)
    return all(at is not None and at > timezone.now() - _LOOKED_WITHIN for at in looked)


def _links(video: OutreachMessage) -> QuerySet[SharedVideo]:
    return chats.links_in([newest_words(video.text)])


@dataclass(frozen=True)
class Watched:
    """What the shop did with the videos of one email."""

    # How many videos the email brought, and how many of them were played.
    videos: int
    played: int
    last_at: datetime | None
    to_the_end: bool
    furthest: str
    # False for a video from before shared links: nothing says if it was played.
    known: bool


def _plays(links: Iterable[SharedVideo]) -> list[Row]:
    return real_plays(links, staff_looks.staff_viewers())


def watched(video: OutreachMessage, records: ShopRecords | None = None) -> Watched:
    links = records.videos_in([newest_words(video.text)]) if records else list(_links(video))
    plays = records.plays(links) if records else _plays(links)
    furthest = max(plays, key=lambda row: row.details.get("furthest") or 0.0, default=None)
    return Watched(
        videos=len(links),
        played=len({row.shared_video_id for row in plays}),
        last_at=max((row.at for row in plays), default=None),
        to_the_end=any(row.details.get("ended") for row in plays),
        furthest=timeline.played_to(furthest.details) if furthest else "",
        known=bool(links),
    )


def day(when: datetime) -> str:
    """ "Dec 19", in Julian's own time."""
    local = when.astimezone(timeline.PACIFIC)
    return f"{local:%b} {local.day}"


def moment(when: datetime, *, year: bool = False) -> str:
    """ "Dec 19, 6:05 PM" or "Dec 19, 2026, 6:05 PM", in Julian's own time."""
    local = when.astimezone(timeline.PACIFIC)
    date = f"{day(when)}, {local.year}" if year else day(when)
    return f"{date}, {local:%-I:%M %p}"


def watched_words(video: OutreachMessage, records: ShopRecords | None = None) -> str:
    """ "Watched the video Dec 19, to the end." """
    seen = watched(video, records)
    if not seen.known:
        return f"You sent the video {day(video.at)}."
    what = "the video" if seen.videos == 1 else "the videos"
    if seen.last_at is None:
        return f"Hasn't watched {what} you sent {day(video.at)}."
    if seen.videos > 1:
        what = f"{seen.played} of the {seen.videos} videos"
    how_far = "to the end" if seen.to_the_end else f"up to {seen.furthest}"
    return f"Watched {what} {day(seen.last_at)}, {how_far}."


NOT_WATCHED = 'The shop has not watched yet, so "Haven\'t had time to look yet" is an answer.'


def facts(video: OutreachMessage) -> list[str]:
    """What the follow-up's writer is told of the silence."""
    seen = watched(video)
    many = f"{seen.videos} video ads" if seen.videos > 1 else "a video ad"
    said = [f"Julian sent {many} on {day(video.at)}, and the shop has not answered since."]
    if seen.last_at is not None:
        said.append(watched_words(video).replace("Watched", "The shop watched", 1))
    elif seen.known:
        said.append(NOT_WATCHED)
    else:
        said.append("It is not known if the shop watched.")
    return said


# "Haven't had time to look yet", "didn't get a chance to watch it", "I haven't watched it".
# Not "haven't had time to post".
_NOT_LOOKED = re.compile(
    r"\b(?:haven|hadn|didn|not)\W?t?\s+(?:yet\s+)?"
    r"(?:(?:had|have|got|gotten|get|found|find)\s+(?:\w+\s+){0,2}(?:time|chance|moment|minute)\b"
    r"(?:\s+(?:to|for|yet|and)){0,3}\s+(?:\w+\s+)?)?"
    r"(?:look|watch|see|seen|view|check|open)(?:ed)?\b",
    re.IGNORECASE,
)


def wrong_with(text: str, video: OutreachMessage) -> str:
    """Why this follow-up doesn't fit what is known, or ""."""
    if watched(video).last_at is not None and _NOT_LOOKED.search(text):
        return "The shop watched the video, so “Haven't had time to look yet” doesn't fit."
    return ""


# --- How long the shop has waited ---


def waits_since(draft: Draft, records: ShopRecords | None = None) -> datetime | None:
    """Since when the shop waits for this email: its first one after Julian's last. For a video,
    also its first clear yes after the last video he sent, as an email without the video (the
    automatic reply, a short note) is not what it waits for. An email Julian skipped, or that is
    only a letter, waits for nothing, nor does a yes once the shop made an ad itself. None when it
    waits for nothing: a follow-up comes after the shop's own silence. An email he asked for and
    then skipped says nothing of the shop's own."""
    if draft.kind == Kind.FOLLOW_UP:
        return None
    records = records or ShopRecords([draft.thread])

    def counts(thread_id: int | None) -> bool:
        return draft.kind == Kind.VIDEO_READY or thread_id == draft.thread_id

    answers_done: dict[int, datetime | None] = {}
    videos_done: datetime | None = None
    for done in records.done_drafts(draft.thread):
        if done.state != State.SKIPPED or not counts(done.thread_id):
            continue
        if done.kind != Kind.ASKED_FOR:
            answers_done[done.thread_id] = _last(answers_done.get(done.thread_id), done.last_at)
        if done.kind in _NO_VIDEO:
            videos_done = _last(videos_done, done.last_at)
    links = records.links(draft.thread)
    own_ad = _last(*(link.started_at for link in links if counts(link.thread_id)))
    emails = [email for email in records.emails(draft.thread) if counts(email.thread_id)]
    unanswered: datetime | None = None
    said_yes: datetime | None = None
    for email in emails:
        if email.sender == Sender.JULIAN:
            unanswered = None
            if _videos_in([newest_words(email.text)]):
                said_yes = None
        elif email.pile != Pile.MACHINE and not letters.is_only_a_letter(email, emails):
            if not _by(email.at, answers_done.get(email.thread_id)):
                unanswered = unanswered or email.at
            if email.pile == Pile.YES and not _by(email.at, videos_done, own_ad):
                said_yes = said_yes or email.at
    waits = [unanswered, said_yes if draft.kind == Kind.VIDEO_READY else None]
    return min((at for at in waits if at is not None), default=None)


def _last(*moments: datetime | None) -> datetime | None:
    return max((moment for moment in moments if moment is not None), default=None)


def _by(at: datetime, *moments: datetime | None) -> bool:
    return any(moment is not None and at <= moment for moment in moments)


def is_late(draft: Draft) -> bool:
    return is_too_long(waits_since(draft), OutreachSettings.current().late_after_hours)


def is_too_long(since: datetime | None, hours: int) -> bool:
    """Whether a shop that waits since then has waited more than Julian's number of hours."""
    return since is not None and since < timezone.now() - timedelta(hours=hours)


def waited_words(since: datetime) -> str:
    """ "31 hours", and from 48 hours on "2 days 3 hours"."""
    hours = (timezone.now() - since) // timedelta(hours=1)
    if hours < 1:
        return "less than an hour"
    if hours < 48:
        return _many(hours, "hour")
    days, left = divmod(hours, 24)
    return _many(days, "day") + (f" {_many(left, 'hour')}" if left else "")


def _many(count: int, what: str) -> str:
    return f"{count} {what}" if count == 1 else f"{count} {what}s"


def crossed_words(hours: int) -> str:
    """Under a draft Julian changed before the shop had waited too long."""
    return (
        f"This shop has now waited more than {_many(hours, 'hour')}. "
        "Your words are from before that."
    )


LATE = "Julian is late."
NOT_LATE = "Julian is not late."


def wait_facts(draft: Draft) -> list[str]:
    """What the writer is told of now and of the wait. Code says if it is late: a model counts
    time badly."""
    now = timezone.now()
    said = [f"It is {moment(now, year=True)}, Pacific time, as every time given here."]
    since = waits_since(draft)
    if since is not None:
        said.append(
            f"The shop has waited {waited_words(since)} for this email, since {moment(since)}. "
            + (LATE if is_late(draft) else NOT_LATE)
        )
    return said


# --- A video owed ---


def _maybe_owed() -> QuerySet[OutreachThread, int]:
    sent = OutreachMessage.objects.filter(
        thread=OuterRef("pk"), sender=Sender.JULIAN, text__iregex=_VIDEO
    )
    decided = Draft.objects.filter(thread=OuterRef("pk"), state=State.SKIPPED).filter(
        kind__in=_NO_VIDEO
    )
    return (
        OutreachThread.objects.filter(~Exists(sent), ~Exists(decided), never_write=False)
        .annotate(yes=Max("messages__at", filter=Q(messages__pile=Pile.YES)))
        .annotate(since=Coalesce(F("auto_replied_at"), F("yes")))
        .filter(since__lte=timezone.now() - OWED_AFTER, shop_link__started_at=None)
        .values_list("pk", flat=True)
    )


def said_yes_at(thread: OutreachThread, records: ShopRecords | None = None) -> datetime | None:
    """When the shop said yes: its newest clear yes, or the one the automatic reply answered."""
    replied = thread.auto_replied_at
    yes = _last(
        *(
            email.at
            for email in (records or ShopRecords([thread])).emails(thread)
            if email.thread_id == thread.pk
            and email.pile == Pile.YES
            and (replied is None or email.at <= replied)
        )
    )
    return yes or replied


def ad_begun(draft: Draft, records: ShopRecords) -> Session | None:
    """The chat this shop's ad was started in, for a draft that asks for its video: the newest
    that staff picked the shop for since its first clear yes (a later one doesn't make what was
    done since the first undone), or since its product was not found."""
    since: datetime | None = draft.made_at
    if draft.kind != Kind.NO_PAGE:
        yes = (email.at for email in records.emails(draft.thread) if email.pile == Pile.YES)
        since = min(yes, default=None) or records.first_automatic_reply_at(draft.thread)
    picked = records.picked_chats(draft.thread)
    return next((one for one in picked if since and one.created_at >= since), None)


def is_owed(thread: OutreachThread, known: chats.Shops) -> bool:
    """Whether the shop said yes 2 days ago and still waits for its video: none was emailed or
    is being made by itself, it didn't make one with its own link, and Julian didn't skip it."""
    shops = same_shop(thread)
    since = thread.auto_replied_at or said_yes_at(thread)
    if since is None or since > timezone.now() - OWED_AFTER:
        return False
    if video_was_emailed(shops):
        return False
    if made_its_own(shops):
        return False
    under_way = AutomaticAd.under_way()
    if under_way.exists() and under_way.filter(thread__in=known.same_shop(thread)).exists():
        return False  # Its own row says how that ad stands.
    of_shop = Draft.objects.filter(thread__in=shops)
    decided = Q(state=State.SKIPPED, kind__in=_NO_VIDEO)
    if of_shop.filter(decided | Q(state=State.SENT, kind=Kind.VIDEO_READY)).exists():
        return False
    # Two threads with one shop still owe it one video.
    return (
        not of_shop.filter(state=State.WAITING, kind=Kind.VIDEO_OWED)
        .exclude(thread=thread)
        .exists()
    )


def owed_words(thread: OutreachThread, records: ShopRecords | None = None) -> tuple[str, str]:
    """What the row says, and the end of it that stands out."""
    records = records or ShopRecords([thread])
    yes = said_yes_at(thread, records)
    said = f"Said yes {_ago(yes)}" if yes else "Said yes"
    if thread.auto_replied_at is None:
        return f"{said}.", "No video was sent."
    if any(link.thread_id == thread.pk and link.opened_at for link in records.links(thread)):
        return f"{said}, got the automatic reply,", "opened its link but made no ad."
    return f"{said}, got the automatic reply,", "hasn't used its link."


def _ago(when: datetime) -> str:
    days = (
        timezone.now().astimezone(timeline.PACIFIC).date()
        - when.astimezone(timeline.PACIFIC).date()
    ).days
    return f"{days} days ago" if days <= 7 else day(when)


def product_pages(threads: Iterable[OutreachThread]) -> dict[int, tuple[str, str]]:
    """Where to make each shop's ad from, by the thread's id, with the button's words: its
    product's page, or its site where that page isn't known."""
    links = {
        link.thread_id: link.product_page
        for link in ShopLink.objects.filter(thread__in=threads).exclude(product_page="")
    }
    found = {}
    for thread in threads:
        if page := links.get(thread.pk):
            found[thread.pk] = (page, "Open its product page")
        elif thread.website:
            found[thread.pk] = (f"https://{thread.website}", "Open its site")
    return found
