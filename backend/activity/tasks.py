"""The activity app's periodic work."""

from datetime import datetime

from celery import shared_task

from . import ready_mail, staff_mail


@shared_task
def mail_staff_about_shops(*, now: datetime | None = None) -> None:
    """Every minute (adforge/settings.py:CELERY_BEAT_SCHEDULE): staff's emails about shops
    that signed up, got their first ad, or came back."""
    staff_mail.send_due(now=now)


@shared_task
def mail_owners_ads_ready(*, now: datetime | None = None) -> None:
    """Every minute (adforge/settings.py:CELERY_BEAT_SCHEDULE): the email to a shop owner
    when the ads they picked are ready (spec #1787)."""
    ready_mail.send_due(now=now)
