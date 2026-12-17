"""The activity app's periodic work."""

from datetime import datetime

from celery import shared_task

from . import staff_mail


@shared_task
def mail_staff_about_shops(*, now: datetime | None = None) -> None:
    """Every minute (adforge/settings.py:CELERY_BEAT_SCHEDULE): staff's emails about shops
    that signed up, got their first ad, or came back."""
    staff_mail.send_due(now=now)
