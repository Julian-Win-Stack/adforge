"""What is kept of the shops of some email threads: their emails, drafts, links, notes and who
watched. Each kind is read once for all of them, and only when it is asked for, so that To send
asks the database as often for 200 drafts as for 5. What it means is for silence.py and notes.py
to say."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime
from functools import cached_property
from typing import NamedTuple

from django.db.models import QuerySet
from django.db.models.functions import Upper

from activity import staff_looks, timeline
from activity.models import Row, SharedAnswer
from chat.models import Session, SharedVideo

from . import chats
from .models import Draft, OutreachMessage, OutreachThread, ShopLink, ShopNote


class DoneDraft(NamedTuple):
    """A draft that was sent or skipped, and when the thread's newest email then was."""

    thread_id: int
    kind: str
    state: str
    last_at: datetime | None


class ShopRecords:
    """The shops of these threads. A shop is every thread at the same address, as
    `silence.same_shop` has it, or the threads of `of_shop` when given."""

    def __init__(
        self, threads: Iterable[OutreachThread], of_shop: QuerySet[OutreachThread] | None = None
    ) -> None:
        self._listed = {thread.pk for thread in threads}
        self._of_shop = of_shop

    @cached_property
    def _shop_of(self) -> dict[int, str]:
        """The shop of each thread, by the thread's id. The database compares the addresses."""
        if self._of_shop is not None:
            return dict.fromkeys([*self._of_shop.values_list("pk", flat=True), *self._listed], "")
        address = Upper("shop_email")
        listed = OutreachThread.objects.filter(pk__in=self._listed).values(address=address)
        return dict(
            OutreachThread.objects.annotate(address=address)
            .filter(address__in=listed)
            .values_list("pk", "address")
        )

    def _name(self, thread: OutreachThread) -> str:
        """ "" for a thread that was deleted this moment: nothing is kept of it."""
        return self._shop_of.get(thread.pk, "")

    def first_automatic_reply_at(self, thread: OutreachThread) -> datetime | None:
        return self._first_automatic_reply_at.get(self._name(thread))

    @cached_property
    def _first_automatic_reply_at(self) -> dict[str, datetime | None]:
        replied = OutreachThread.objects.filter(pk__in=self._shop_of, auto_replied_at__isnull=False)
        first: dict[str, datetime | None] = {}
        for thread_id, at in replied.order_by("-auto_replied_at").values_list(
            "pk", "auto_replied_at"
        ):
            first[self._shop_of[thread_id]] = at
        return first

    def _by_shop[T](
        self, found: Iterable[T], thread_of: Callable[[T], int | None]
    ) -> dict[str, list[T]]:
        shops: dict[str, list[T]] = defaultdict(list)
        for one in found:
            thread_id = thread_of(one)
            if thread_id is not None:
                shops[self._shop_of[thread_id]].append(one)
        return shops

    def emails(self, thread: OutreachThread) -> list[OutreachMessage]:
        """The shop's emails and Julian's to it, oldest first."""
        return self._emails.get(self._name(thread), [])

    def newest_email(self, thread: OutreachThread) -> OutreachMessage | None:
        """The newest email of this one thread that is no machine reply, as
        `drafts.newest_message` has it."""
        return next(
            (
                email
                for email in reversed(self.emails(thread))
                if email.thread_id == thread.pk and email.pile != OutreachThread.Pile.MACHINE
            ),
            None,
        )

    @cached_property
    def _emails(self) -> dict[str, list[OutreachMessage]]:
        found = OutreachMessage.objects.filter(thread__in=self._shop_of).order_by("at", "pk")
        return self._by_shop(found, lambda email: email.thread_id)

    def done_drafts(self, thread: OutreachThread) -> list[DoneDraft]:
        return self._done_drafts.get(self._name(thread), [])

    @cached_property
    def _done_drafts(self) -> dict[str, list[DoneDraft]]:
        found = (
            Draft.objects.filter(thread__in=self._shop_of)
            .filter(state__in=[Draft.State.SENT, Draft.State.SKIPPED])
            .values_list("thread_id", "kind", "state", "last_message__at")
        )
        return self._by_shop((DoneDraft(*one) for one in found), lambda draft: draft.thread_id)

    def links(self, thread: OutreachThread) -> list[ShopLink]:
        """The shop's own links, one a thread at most."""
        return self._links.get(self._name(thread), [])

    @cached_property
    def _links(self) -> dict[str, list[ShopLink]]:
        found = ShopLink.objects.filter(thread__in=self._shop_of)
        return self._by_shop(found, lambda link: link.thread_id)

    def notes(self, thread: OutreachThread) -> list[ShopNote]:
        """What Julian told AdForge about the shop, oldest first."""
        return self._notes.get(self._name(thread), [])

    @cached_property
    def _notes(self) -> dict[str, list[ShopNote]]:
        found = ShopNote.objects.filter(thread__in=self._shop_of).order_by("at", "pk")
        return self._by_shop(found, lambda note: note.thread_id)

    def picked_chats(self, thread: OutreachThread) -> list[Session]:
        """The chats staff picked this shop for by hand, as Start its ad does, newest first."""
        return self._picked_chats.get(self._name(thread), [])

    @cached_property
    def _picked_chats(self) -> dict[str, list[Session]]:
        found = chats.made_by_staff().filter(shop_chat__thread__in=self._shop_of)
        return self._by_shop(
            found.order_by("-created_at"), lambda session: session.shop_chat.thread_id
        )

    # --- The videos Julian emailed ---

    def videos_in(self, texts: Iterable[str]) -> list[SharedVideo]:
        """The shared videos whose links are in these words of Julian's emails."""
        tokens = {token for text in texts for token in chats.watch_tokens(text)}
        return [self._videos[token] for token in tokens if token in self._videos]

    @cached_property
    def _videos(self) -> dict[str, SharedVideo]:
        texts = [
            email.text
            for emails in self._emails.values()
            for email in emails
            if email.sender == OutreachMessage.Sender.JULIAN
        ]
        return {video.token: video for video in chats.links_in(texts)}

    def plays(self, videos: Iterable[SharedVideo]) -> list[Row]:
        """The real plays of these videos."""
        return [row for video in videos for row in self._plays.get(video.pk, [])]

    @cached_property
    def _plays(self) -> dict[int, list[Row]]:
        plays: dict[int, list[Row]] = defaultdict(list)
        for row in real_plays(self._videos.values(), self._staff_viewers):
            if row.shared_video_id is not None:
                plays[row.shared_video_id].append(row)
        return plays

    def is_answered(self, videos: Iterable[SharedVideo]) -> bool:
        """Whether anyone but staff answered under one of these videos."""
        return any(video.pk in self._answered for video in videos)

    @cached_property
    def _answered(self) -> set[int]:
        answers = SharedAnswer.objects.filter(shared_video__in=self._videos.values())
        others = answers.exclude(viewer__in=self._staff_viewers)
        return set(others.values_list("shared_video_id", flat=True))

    @cached_property
    def _staff_viewers(self) -> set[str]:
        return staff_looks.staff_viewers()


def real_plays(videos: Iterable[SharedVideo], staff: set[str]) -> list[Row]:
    """The real plays of these videos: ones that moved, and not staff's."""
    return [
        row
        for row in Row.objects.filter(shared_video__in=videos, kind=Row.Kind.SHARED_PLAY)
        if staff_looks.counts(row, staff) and timeline.moved(row.details)
    ]
