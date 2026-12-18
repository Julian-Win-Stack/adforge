"""The pointer at Mark a fix (ticket #1807): a lit Mark a fix button and a bubble under each
finished ad of a shop owner's first batch, until they press Mark a fix or the bubble's X.

The first batch is the ads one answer picked first: the account's earliest picked ad, dropped
ones included, and the ads of its chat picked with it. An Ideas card answer stamps every ad
it picks with the card's answer time (agents/plan_card.py:_picked_at); an answer the Producer
reads from the owner's words stamps each ad as it saves it, a moment apart, so ads picked
within BATCH_WINDOW of the first are one batch. The window is far shorter than any second
pick ("Make this idea too" needs the owner to press again). A copied chat keeps its ads'
picked times, so the older chat comes first on a tie.

Nothing here writes a chat message or reaches the Producer."""

import uuid
from datetime import timedelta

from django.contrib.auth.models import AnonymousUser, User

from chat.models import Session
from jobs.models import Job, ProducedItem

from .models import FixPointerEnd
from .post_question import asked_account

BATCH_WINDOW = timedelta(seconds=5)


class NotPointed(Exception):
    """The ad is not the account's, not of its first batch, or not in this chat."""


def _first_batch(user: User) -> list[uuid.UUID]:
    """The ids of the ads the account's first answer picked, dropped ones included."""
    first = (
        Job.with_dropped.filter(session__owner=user, picked_at__isnull=False)
        .order_by("picked_at", "session__created_at", "pk")
        .values("session_id", "picked_at")
        .first()
    )
    if first is None or first["picked_at"] is None:
        return []
    return list(
        Job.with_dropped.filter(
            session_id=first["session_id"],
            picked_at__gte=first["picked_at"],
            picked_at__lte=first["picked_at"] + BATCH_WINDOW,
        ).values_list("pk", flat=True)
    )


def _owner(user: User | AnonymousUser, session: Session) -> User | None:
    if not asked_account(user) or session.owner_id != user.pk:
        return None
    assert isinstance(user, User)
    return user


def pointed(user: User | AnonymousUser, session: Session) -> list[int]:
    """GET /api/sessions/<id>/fix-pointer/: the numbers of this chat's finished ads that
    still show the pointer to its signed-in owner. Staff, the machine key and other accounts
    get none."""
    owner = _owner(user, session)
    if owner is None:
        return []
    return list(
        Job.objects.filter(session=session, pk__in=_first_batch(owner))
        .filter(produced__kind=ProducedItem.Kind.FINISHED_AD)
        .exclude(pk__in=FixPointerEnd.objects.filter(user=owner).values("job"))
        .distinct()
        .order_by("number")
        .values_list("number", flat=True)
    )


def end(user: User | AnonymousUser, session: Session, ad: int, how: str) -> None:
    """The owner pressed Mark a fix (`marked_fix`) or the bubble's X (`closed`) on `ad`: it
    never shows the pointer again. Ending it twice keeps the first."""
    how = FixPointerEnd.How(how)
    owner = _owner(user, session)
    if owner is None:
        raise NotPointed
    job = Job.with_dropped.filter(session=session, number=ad, pk__in=_first_batch(owner)).first()
    if job is None:
        raise NotPointed
    FixPointerEnd.objects.get_or_create(
        user=owner, job=job, defaults={"session": session, "how": how}
    )
