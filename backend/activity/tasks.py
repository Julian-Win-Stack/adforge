"""The activity app's periodic work."""

from datetime import datetime

from celery import shared_task

from . import (
    answer_mail,
    health,
    ready_mail,
    screens,
    staff_mail,
    stuck_alerts,
    visit_mail,
    watch_mail,
)


@shared_task
def mail_staff_about_shops(*, now: datetime | None = None) -> None:
    """Every minute (adforge/settings.py:CELERY_BEAT_SCHEDULE): staff's emails about shops
    that signed up or got their first ad, then those about each visit (activity/visit_mail.py)."""
    staff_mail.send_due(now=now)
    visit_mail.send_due(now=now)


@shared_task
def mail_owners_ads_ready(*, now: datetime | None = None) -> None:
    """Every minute (adforge/settings.py:CELERY_BEAT_SCHEDULE): the email to a shop owner
    when the ads they picked are ready (spec #1787)."""
    ready_mail.send_due(now=now)


@shared_task
def mail_staff_when_shops_get_stuck(*, now: datetime | None = None) -> None:
    """Every minute (adforge/settings.py:CELERY_BEAT_SCHEDULE): staff's stuck alerts read
    from what the app saved (spec #1830, activity/stuck_alerts.py)."""
    stuck_alerts.send_due(now=now)


@shared_task
def mail_staff_when_shared_videos_are_watched(*, now: datetime | None = None) -> None:
    """Every minute (adforge/settings.py:CELERY_BEAT_SCHEDULE): staff's watch emails about
    shared video links (spec #1971, activity/watch_mail.py), and any email about an answer
    under one that was lost (activity/answer_mail.py)."""
    watch_mail.send_due(now=now)
    answer_mail.send_missed(now=now)


@shared_task
def mail_staff_shared_answer(answer_id: int) -> None:
    """Queued by an answer under a shared video (ticket #2015): staff's email about it."""
    answer_mail.send(answer_id)


@shared_task
def check_in() -> None:
    """Every minute (adforge/settings.py:CELERY_BEAT_SCHEDULE): the worker's check-in for the
    health page (activity/health.py). A stopped worker, a stopped beat or a jammed queue
    leaves it old."""
    health.checked_in()


@shared_task
def delete_old_screen_recordings() -> int:
    """Every night (adforge/settings.py:CELERY_BEAT_SCHEDULE): screen recordings past
    `screens.KEPT_DAYS`; how many parts went."""
    return screens.delete_old()
