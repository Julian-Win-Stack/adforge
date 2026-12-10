from celery import shared_task
from django.contrib.auth.models import User

from . import ad_limit


@shared_task
def mail_money_stop(user_id: int) -> None:
    """Emails staff that the account reached its money limit (accounts/ad_limit.py)."""
    owner = User.objects.filter(pk=user_id).first()
    if owner is not None:
        ad_limit.mail_staff(owner)
