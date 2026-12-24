"""The Post question (ticket #1774): "Would you post this ad?", asked under each of an
account's first three finished ads once its owner has watched it. Which ads are still to be
asked about, saving the answer, and which answers are due to be mailed to staff.

Only staff read the answers: nothing here writes a chat message or reaches the Producer."""

import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from django.contrib.auth.models import AnonymousUser, User
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.auth import MACHINE_USERNAME
from chat.models import Session
from jobs.models import Job, ProducedItem

from .models import PostAnswer, Row

# An account is asked about this many of its ads: its earliest picked, dropped ones included.
FIRST_ADS = 3
WHY_LIMIT = 2000
# A pick that never got a Send is mailed this long after it was given.
SEND_WAIT = timedelta(minutes=10)


class NotAsked(Exception):
    """The ad is not the account's, not among its first three, or not in this chat."""


class AlreadyAnswered(Exception):
    """The ad's box was closed, or its answer was sent: it takes no more answers."""


def asked_account(user: User | AnonymousUser) -> bool:
    return user.is_authenticated and not user.is_staff and user.get_username() != MACHINE_USERNAME


def _first_ads(user: User) -> list[uuid.UUID]:
    """The ids of the account's first three ads by when each was picked, in every chat."""
    return list(
        Job.with_dropped.filter(session__owner=user, picked_at__isnull=False)
        .order_by("picked_at", "pk")
        .values_list("pk", flat=True)[:FIRST_ADS]
    )


def _askable(user: User | AnonymousUser, session: Session) -> list[Job]:
    """This chat's ads among the owner's first three, finished, in the chat and not yet
    answered or closed, by number."""
    if not asked_account(user) or session.owner_id != user.pk:
        return []
    assert isinstance(user, User)
    return list(
        Job.objects.filter(session=session, pk__in=_first_ads(user))
        .filter(produced__kind=ProducedItem.Kind.FINISHED_AD)
        .exclude(pk__in=PostAnswer.objects.filter(user=user).values("job"))
        .distinct()
        .order_by("number")
    )


def _watches(user: User, session: Session, numbers: Sequence[int]) -> Counter[int]:
    """The ads whose finished video a recorded play took to half its length or its end, with
    how many of those plays began before half. One that began later only carries on a play
    already counted: Mark a fix opens its own player where the owner stopped."""
    plays = Row.objects.filter(
        user=user,
        session=session,
        kind=Row.Kind.PLAY,
        details__what=ProducedItem.Kind.FINISHED_AD,
        details__ad__in=list(numbers),
    ).values_list("details", flat=True)
    seen = Counter[int]()
    for said in plays:
        length = said.get("length") or 0
        if said.get("ended") or (length > 0 and (said.get("furthest") or 0) >= length / 2):
            seen[said["ad"]] += (said.get("from") or 0) < length / 2 or length == 0
    return seen


def watched_ads(user: User | AnonymousUser, session: Session) -> list[int]:
    """The chat's finished ads its signed-in owner has watched (a recorded play to half or
    the end), asked about or not: the page shows the founding offer after a download of one.
    Staff and other accounts get none."""
    if not asked_account(user) or session.owner_id != user.pk:
        return []
    assert isinstance(user, User)
    numbers = list(
        Job.objects.filter(session=session, produced__kind=ProducedItem.Kind.FINISHED_AD)
        .values_list("number", flat=True)
        .distinct()
    )
    return sorted(_watches(user, session, numbers)) if numbers else []


def offered(user: User | AnonymousUser, session: Session) -> list[dict[str, Any]]:
    """GET /api/sessions/<id>/post-question/: the chat's ads still to be asked about for
    the signed-in owner, whether a recorded play already reached half, and whether a second
    one did. `first` is the account's first ad, which is asked in Julian's words (ticket
    #2074). Staff and other accounts get none."""
    jobs = _askable(user, session)
    if not jobs:
        return []
    assert isinstance(user, User)
    seen = _watches(user, session, [job.number for job in jobs])
    first = _first_ads(user)[0]
    return [
        {
            "ad": job.number,
            "watched": job.number in seen,
            "first": job.pk == first,
            "watched_again": seen[job.number] > 1,
        }
        for job in jobs
    ]


def save(
    user: User | AnonymousUser,
    session: Session,
    ad: int,
    answer: str,
    why: str | None = None,
) -> PostAnswer:
    """Saves the owner's pick (`why` None) or their Send (`why` given, blank allowed). A
    pick may change until Send; a close or a Send is final."""
    answer = PostAnswer.Answer(answer)
    if not asked_account(user) or session.owner_id != user.pk:
        raise NotAsked
    assert isinstance(user, User)
    with transaction.atomic():
        job = Job.with_dropped.filter(session=session, number=ad, pk__in=_first_ads(user)).first()
        if job is None:
            raise NotAsked
        kept = PostAnswer.objects.select_for_update().filter(user=user, job=job).first()
        if kept is None:
            kept = PostAnswer(user=user, job=job, session=session)
        elif kept.answer == PostAnswer.Answer.CLOSED or kept.why_sent_at is not None:
            raise AlreadyAnswered
        elif answer == PostAnswer.Answer.CLOSED:
            # Closing after a pick keeps the pick, which is all the box knew.
            raise AlreadyAnswered
        kept.answer = answer
        if why is not None and answer != PostAnswer.Answer.CLOSED:
            kept.why = why[:WHY_LIMIT]
            kept.why_sent_at = timezone.now()
        kept.save()
    return kept


def due_to_mail(now: datetime | None = None) -> list[PostAnswer]:
    """The answers staff should hear about now: a Send, or a pick given SEND_WAIT ago that
    never got one. Closes are never mailed. The caller keeps what it already mailed."""
    now = now or timezone.now()
    return list(
        PostAnswer.objects.exclude(answer=PostAnswer.Answer.CLOSED)
        .filter(Q(why_sent_at__isnull=False) | Q(answered_at__lte=now - SEND_WAIT))
        .select_related("user", "job", "session")
        .order_by("answered_at", "pk")
    )
