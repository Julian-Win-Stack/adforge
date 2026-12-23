"""Staff's Feedback tab: every answer to the question under a shared video (ticket #2015),
newest first, and all there is about the person who gave one: the video, what they did with
the videos they were sent, their other answers, their email thread and their steps in the app.
Staff's own looks are left out (activity/staff_looks.py)."""

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from django.db.models import Q, QuerySet

from adforge import file_store
from chat.models import SharedVideo
from chat.sharing import watch_link
from outreach import chats
from outreach.models import OutreachThread

from . import answer_mail, staff_looks, timeline
from .models import Row, SharedAnswer

# The migration the question's answers came with: before it, nobody was asked.
_ASKED_FROM = "0007_shared_answer"
# The one that seeing the question came with.
_SAW_FROM = "0010_shared_asked"


def answers() -> QuerySet[SharedAnswer]:
    """Every answer but staff's own, newest first, with what `chats.shops_of_links` reads."""
    chat = "shared_video__attachment__message__session"
    return (
        SharedAnswer.objects.exclude(viewer__in=staff_looks.staff_viewers())
        .select_related(f"{chat}__shop_chat", f"{chat}__staff_note", f"{chat}__product")
        .order_by("-answered_at", "-pk")
    )


def everything() -> dict[str, Any]:
    """GET /api/activity/feedback/: how many people watched a video that asks to the end since
    the question began, saw the question (an answer means they did) and answered, and every
    answer. Seeing it is recorded from `saw_from` only."""
    found = list(answers())
    asked_from = timeline.recorded_from(_ASKED_FROM)
    chat = "shared_video__attachment__message__session"
    # The links that ask, as shared_question.asks tells.
    asks = Q(**{f"{chat}__owner__is_staff": True}) | Q(
        **{f"{chat}__owner": None}, shared_video__made_by__is_staff=True
    )
    did = _rows(asks).exclude(viewer="")
    finished = did.filter(kind=Row.Kind.SHARED_PLAY, details__ended=True, at__gte=asked_from)
    saw = did.filter(kind=Row.Kind.SHARED_ASKED).values_list("viewer", flat=True)
    answered = {one.viewer for one in found}
    return {
        "asked_from": asked_from,
        "watched_to_the_end": finished.values("viewer").distinct().count(),
        "saw_the_question": len(answered.union(saw)),
        "saw_from": timeline.recorded_from(_SAW_FROM),
        "answered": len(answered),
        "answers": _listed(found),
    }


def one(answer: SharedAnswer, base_url: str) -> dict[str, Any]:
    """GET /api/activity/feedback/<id>/: one of `answers()` with all there is about its person."""
    link = answer.shared_video
    video = link.attachment
    whose = chats.shops_of_links([link])[link.pk]
    thread = whose.thread
    person = timeline.of_thread(thread) if thread else None
    on_this = _rows(Q(shared_video=link)).exclude(viewer=answer.viewer).exclude(viewer="")
    theirs = [one for one in _rows(Q(viewer=answer.viewer)).order_by("-at", "-pk") if one.viewer]
    played = timeline.started(theirs)
    seen = [
        one
        for one in theirs
        if one.kind != Row.Kind.SHARED_PRESSED or timeline.never_started(one, played)
    ]
    return _listed([answer])[0] | {
        "video_file": file_store.url(video.file) if file_store.exists(video.file) else None,
        "video_link": watch_link(base_url, link),
        "video_stopped": link.stopped_at is not None,
        "wrote_to": thread.shop_email if thread else None,
        "seen": [
            {
                "id": one.pk,
                "at": one.at,
                "video": _video(one.shared_video) if one.shared_video else "A video",
                "what": timeline.shared_words(one, to_the_end=True),
                "device": one.details.get("device", ""),
                "browser": one.details.get("browser", ""),
            }
            for one in seen[: timeline.NESTED]
        ],
        "seen_in_all": len(seen),
        "other_people": on_this.values("viewer").distinct().count(),
        "other_answers": _listed(_other_answers(answer, thread)),
        "person": person,
        "no_person": None if person else _why_no_person(whose),
    }


def _why_no_person(whose: chats.LinkShop) -> str:
    if whose.several:
        return "This video fits more than one shop, so we can't tell whose steps to show."
    if whose.thread is None:
        return "We don't know which shop this is, so there are no steps to show."
    return "No account and no link of their own yet."


def _why_no_thread(whose: chats.LinkShop) -> str | None:
    if whose.several:
        return "Fits more than one shop's thread"
    if whose.thread is None:
        return "No email thread found"
    return None if whose.thread.open_url else "Its email thread has no address to open"


def _other_answers(answer: SharedAnswer, thread: OutreachThread | None) -> list[SharedAnswer]:
    """What the same browser, or anyone on another video of the same shop, answered."""
    others = list(answers().exclude(pk=answer.pk))
    whose = chats.shops_of_links({one.shared_video for one in others}) if thread else {}
    shop = thread.shop_email.lower() if thread else ""

    def same_shop(one: SharedAnswer) -> bool:
        its = whose[one.shared_video_id].thread if thread else None
        return its is not None and its.shop_email.lower() == shop

    return [one for one in others if one.viewer == answer.viewer or same_shop(one)]


def _rows(on: Q) -> QuerySet[Row]:
    """What people who are not staff did on shared links."""
    return (
        Row.objects.filter(on, kind__in=timeline.SHARED_KINDS, hidden_at=None)
        .exclude(viewer__in=staff_looks.staff_viewers())
        .select_related("shared_video__attachment")
    )


def _listed(found: Iterable[SharedAnswer]) -> list[dict[str, Any]]:
    """A row of the tab for each answer."""
    listed = list(found)
    whose = chats.shops_of_links({one.shared_video for one in listed})
    did: dict[tuple[int | None, str], list[Row]] = defaultdict(list)
    for row in Row.objects.filter(
        shared_video__in=[one.shared_video_id for one in listed],
        kind__in=(Row.Kind.SHARED_PLAY, Row.Kind.SHARED_DOWNLOAD),
        hidden_at=None,
    ):
        did[row.shared_video_id, row.viewer].append(row)
    rows = []
    for one in listed:
        link = one.shared_video
        thread = whose[link.pk].thread
        session = link.attachment.message.session
        its = did[link.pk, one.viewer]
        rows.append(
            {
                "id": one.pk,
                "at": one.answered_at,
                "shop": answer_mail.shop_name(link, thread),
                "answer": SharedAnswer.Answer(one.answer).label,
                "text": one.text,
                "video": _video(link),
                "watched": answer_mail.watched(its),
                "downloaded": answer_mail.has_downloaded(its),
                "thread_url": (thread.open_url or None) if thread else None,
                "no_thread": _why_no_thread(whose[link.pk]),
                "session": {
                    "id": str(session.pk),
                    "name": session.name,
                    "hidden": session.deleted_at is not None,
                },
            }
        )
    return rows


def _video(link: SharedVideo) -> str:
    return timeline.video_name(link.attachment.ad, link.attachment.scene).capitalize()
