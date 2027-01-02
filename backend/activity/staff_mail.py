"""Emails to staff about shops (spec #1766, "Emails to staff"): when a shop signs up, when
its first ad is finished, and its answer to the Post question (ticket #1774), so the app owner
can write to it while it is fresh. Those about its visits are visit_mail.py's. `send_due` runs
every minute from Celery beat (activity/tasks.py), finds what is due and not yet mailed, and
`mail_once` keeps each email to one send.

No hook in the code that makes ads: everything is read from what the app already saved."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.conf import settings
from django.contrib.auth.models import User
from django.db.models import QuerySet
from django.utils import timezone

from accounts.emails import EmailVideo, send_to_staff
from chat.ad_links import newest_shown

from . import in_the_app, mailed_video, post_question, stuck_alerts, timeline
from .models import Mailed, PostAnswer

SIGNED_UP = "signed_up"
FIRST_AD = "first_ad"
# The owner's answer to the Post question under one ad (ticket #1774); keyed by the ad.
POST_ANSWER = "post_answer"
# The row that says the first run is done: before it, everything already true was marked
# as mailed without sending.
_FIRST_RUN = "first_run"


def mail_once(
    user: User | None,
    kind: str,
    key: str,
    *,
    subject: str,
    lines: list[str],
    video: EmailVideo | None = None,
    now: datetime | None = None,
) -> bool:
    """Emails staff `subject`, `lines` and `video` unless the email (`user`, `kind`, `key`) went
    before; True when it went now. Safe against a second worker or a retry."""
    if not stuck_alerts.claim(user, kind, key, sent=True, now=now or timezone.now()):
        return False
    send_to_staff(subject=subject, lines=lines, video=video)
    return True


def send_due(*, now: datetime | None = None) -> None:
    """Mails staff every email due and not yet mailed. On the first run, and while
    ACTIVITY_ALERTS is off, only marks them as mailed, so nothing already past goes later."""
    now = now or timezone.now()
    first_run = stuck_alerts.claim(None, _FIRST_RUN, "", sent=False, now=now)
    sending = settings.ACTIVITY_ALERTS and not first_run
    for user, kind, key, about in _due(now):
        if not sending:
            stuck_alerts.claim(user, kind, key, sent=False, now=now)
            continue
        subject, lines = _email(user, kind, about, now)
        video = _video(about.answer) if about.answer else None
        mail_once(user, kind, key, subject=subject, lines=lines, video=video, now=now)


@dataclass(frozen=True)
class _About:
    """What one email says happened: when, and the chat it was in."""

    at: datetime
    chat: uuid.UUID | None = None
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


def _email(user: User, kind: str, about: _About, now: datetime) -> tuple[str, list[str]]:
    email = user.email or user.username
    when = timeline.pacific(about.at)
    if about.answer is not None:
        return _post_answer_email(user, email, about, now)
    if kind == SIGNED_UP:
        subject, what = f"New shop signed up: {email}", f"{email} signed up at {when}."
    else:
        subject = f"First ad finished: {email}"
        what = f"{email}'s first ad was finished and shown in their chat at {when}."
    (person,) = timeline.people([user], now=now)
    base = settings.PUBLIC_APP_URL.rstrip("/")
    lines = [
        what,
        in_the_app.where_it_stands(person),
        f"Their activity: {base}/activity/{user.pk}",
    ]
    if about.chat is not None:
        lines.append(f"The chat: {base}/chats/{about.chat}")
    return subject, lines


def _video(answer: PostAnswer) -> EmailVideo | None:
    """The ad the answer is about, as its chat showed it when they answered: it
    may have been remade before the email goes."""
    until = answer.why_sent_at or answer.answered_at
    shown = newest_shown(answer.session, [answer.job_id], until=until).get(answer.job_id)
    return mailed_video.of(shown) if shown else None


def _post_answer_email(
    user: User, email: str, about: _About, now: datetime
) -> tuple[str, list[str]]:
    answer = about.answer
    assert answer is not None
    picked = PostAnswer.Answer(answer.answer).label
    number = answer.job.number
    if answer.why_sent_at is None:
        said = f"{email} answered at {timeline.pacific(answer.answered_at)} and never pressed Send."
    else:
        sent = timeline.pacific(about.at)
        said = f"{email} answered at {timeline.pacific(answer.answered_at)} and sent at {sent}."
    why = f"Why: {answer.why}" if answer.why else "They wrote nothing about why."
    base = settings.PUBLIC_APP_URL.rstrip("/")
    (person,) = timeline.people([user], now=now)
    subject = f"{email} would post ad {number}: {picked}"
    return subject, [
        f"“Would you post this ad?” for ad {number}: {picked}",
        said,
        why,
        in_the_app.where_it_stands(person),
        f"Their activity: {base}/activity/{user.pk}",
        f"The chat: {base}/chats/{answer.session_id}",
    ]
