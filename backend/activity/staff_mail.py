"""Emails to staff about shops (spec #1766, "Emails to staff"): when a shop signs up, when
its first ad is finished, when it comes back, and its answer to the Post question (ticket
#1774), so the app owner can write to it while it is fresh. `send_due` runs every minute
from Celery beat (activity/tasks.py), finds what is due and not yet mailed, and `mail_once`
keeps each email to one send.

No hook in the code that makes ads: everything is read from what the app already saved."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import DateTimeField, OuterRef, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.emails import send_to_staff
from chat.models import Message

from . import post_question, timeline
from .models import Mailed, PostAnswer, Row, Visit

SIGNED_UP = "signed_up"
FIRST_AD = "first_ad"
CAME_BACK = "came_back"
# The owner's answer to the Post question under one ad (ticket #1774); keyed by the ad.
POST_ANSWER = "post_answer"
# The row that says the first run is done: before it, everything already true was marked
# as mailed without sending.
_FIRST_RUN = "first_run"


def mail_once(user: User | None, kind: str, key: str, *, subject: str, lines: list[str]) -> bool:
    """Emails staff `subject` and `lines` unless the email (`user`, `kind`, `key`) went
    before; True when it went now. Safe against a second worker or a retry."""
    if not _mark(user, kind, key, sent=True):
        return False
    send_to_staff(subject=subject, lines=lines)
    return True


def _mark(user: User | None, kind: str, key: str, *, sent: bool) -> bool:
    """Records the email as mailed; False when it was already."""
    try:
        with transaction.atomic():
            Mailed.objects.create(user=user, kind=kind, key=key, sent=sent)
    except IntegrityError:
        return False
    return True


def send_due(*, now: datetime | None = None) -> None:
    """Mails staff every email due and not yet mailed. On the first run, and while
    ACTIVITY_ALERTS is off, only marks them as mailed, so nothing already past goes later."""
    now = now or timezone.now()
    first_run = _mark(None, _FIRST_RUN, "", sent=False)
    sending = settings.ACTIVITY_ALERTS and not first_run
    for user, kind, key, about in _due(now):
        if not sending:
            _mark(user, kind, key, sent=False)
            continue
        subject, lines = _email(user, kind, about, now)
        mail_once(user, kind, key, subject=subject, lines=lines)


@dataclass(frozen=True)
class _About:
    """What one email says happened: when, and the chat or visit it was in."""

    at: datetime
    chat: uuid.UUID | None = None
    away: timedelta = timedelta()
    device: str = ""
    answer: PostAnswer | None = None


_Due = tuple[User, str, str, _About]


def _due(now: datetime) -> list[_Due]:
    shops = timeline.shops()
    found: list[_Due] = []
    for user in shops.filter(date_joined__lte=now).exclude(pk__in=_mailed(SIGNED_UP)):
        found.append((user, SIGNED_UP, "", _About(user.date_joined)))
    waiting = {user.pk: user for user in shops.exclude(pk__in=_mailed(FIRST_AD))}
    for owner, (chat, shown) in timeline.first_ads_shown(waiting).items():
        if shown <= now:
            found.append((waiting[owner], FIRST_AD, "", _About(shown, chat=chat)))
    found += _came_back(now)
    found += _post_answers(now)
    return found


def _post_answers(now: datetime) -> list[_Due]:
    """Answers to the Post question: one email per ad, when the why is sent, or
    post_question.SEND_WAIT after a pick that never got a Send."""
    done = set(Mailed.objects.filter(kind=POST_ANSWER).values_list("user_id", "key"))
    found: list[_Due] = []
    for answer in post_question.due_to_mail(now):
        key = str(answer.job_id)
        if (answer.user_id, key) in done:
            continue
        when = answer.why_sent_at or answer.answered_at
        found.append(
            (answer.user, POST_ANSWER, key, _About(when, chat=answer.session_id, answer=answer))
        )
    return found


def _mailed(kind: str) -> QuerySet[Mailed, Any]:
    return Mailed.objects.filter(kind=kind).values("user")


# Kinds of row that say a shop is coming back, not that it was here already.
_COMING_BACK = (
    Row.Kind.SIGN_IN_FAILED,
    Row.Kind.RESET_ASKED,
    Row.Kind.PASSWORD_SET,
    Row.Kind.PAGE_LOADED,
    Row.Kind.PAGE_SHOWN,
)


def _came_back(now: datetime) -> list[_Due]:
    """Visits started in the last day at least timeline.AWAY after the account's previous
    visit or own action ended (or after it signed up): one a day per account, in UTC. A
    sign-in or sign-out is no action: signing in is how a shop comes back, and so are the tries
    before it and the page load that starts the visit."""
    before = OuterRef("started_at")
    visit_end = (
        Visit.objects.filter(user=OuterRef("user"), started_at__lt=before)
        .annotate(end=Coalesce("ended_at", "last_seen_at"))
        .order_by("-end")
        .values("end")[:1]
    )
    row = (
        Row.objects.filter(user=OuterRef("user"), at__lt=before)
        .exclude(kind__in=(*timeline.NOT_ACTIONS, *_COMING_BACK))
        .order_by("-at")
        .values("at")
    )
    said = (
        Message.objects.filter(
            session__owner=OuterRef("user"), role=Message.Role.USER, created_at__lt=before
        )
        .order_by("-created_at")
        .values("created_at")
    )
    visits = (
        Visit.objects.filter(
            user__in=timeline.shops(), started_at__lte=now, started_at__gt=now - timedelta(days=1)
        )
        .select_related("user")
        .annotate(
            visit_end=Subquery(visit_end, output_field=DateTimeField()),
            row_at=Subquery(row[:1]),
            said_at=Subquery(said[:1]),
        )
        .order_by("started_at")
    )
    done = set(Mailed.objects.filter(kind=CAME_BACK).values_list("user_id", "key"))
    found: list[_Due] = []
    for one in visits:
        day = f"{one.started_at.astimezone(UTC):%Y-%m-%d}"
        if (one.user_id, day) in done:
            continue
        ends = [one.user.date_joined, one.visit_end, one.row_at, one.said_at]
        last = max(end for end in ends if end is not None and end <= one.started_at)
        if one.started_at - last >= timeline.AWAY:
            done.add((one.user_id, day))
            away = one.started_at - last
            found.append(
                (one.user, CAME_BACK, day, _About(one.started_at, away=away, device=one.device))
            )
    return found


def _email(user: User, kind: str, about: _About, now: datetime) -> tuple[str, list[str]]:
    email = user.email or user.username
    when = _time(about.at)
    if about.answer is not None:
        return _post_answer_email(user, email, about)
    if kind == SIGNED_UP:
        subject, what = f"New shop signed up: {email}", f"{email} signed up at {when}."
    elif kind == FIRST_AD:
        subject = f"First ad finished: {email}"
        what = f"{email}'s first ad was finished and shown in their chat at {when}."
    else:
        subject = f"{email} came back"
        away = timeline.duration(about.away)
        what = f"{email} came back at {when} on a {about.device}, after {away} away."
    (person,) = timeline.people([user], now=now)
    reached = [step for step in person.steps if step.at is not None]
    base = settings.PUBLIC_APP_URL.rstrip("/")
    lines = [what, "Their steps so far:"]
    lines += [_step(step) for step in reached]
    lines.append(f"Their activity: {base}/activity/{user.pk}")
    if about.chat is not None:
        lines.append(f"The chat: {base}/chats/{about.chat}")
    return subject, lines


def _post_answer_email(user: User, email: str, about: _About) -> tuple[str, list[str]]:
    answer = about.answer
    assert answer is not None
    picked = PostAnswer.Answer(answer.answer).label
    number = answer.job.number
    if answer.why_sent_at is None:
        said = f"{email} answered at {_time(answer.answered_at)} and never pressed Send."
    else:
        said = f"{email} answered at {_time(answer.answered_at)} and sent at {_time(about.at)}."
    why = f"Why: {answer.why}" if answer.why else "They wrote nothing about why."
    base = settings.PUBLIC_APP_URL.rstrip("/")
    subject = f"{email} would post ad {number}: {picked}"
    return subject, [
        f"“Would you post this ad?” for ad {number}: {picked}",
        said,
        why,
        f"Their activity: {base}/activity/{user.pk}",
        f"The chat: {base}/chats/{answer.session_id}",
    ]


def _step(step: timeline.Step) -> str:
    assert step.at is not None
    took = (
        f" ({timeline.duration(timedelta(seconds=step.took_seconds))})"
        if step.took_seconds is not None
        else ""
    )
    return f"{step.label}: {_time(step.at)}{took}"


def _time(when: datetime) -> str:
    return f"{when.astimezone(UTC):%b %d, %H:%M:%S} UTC"
