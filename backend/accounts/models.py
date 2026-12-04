import secrets
from datetime import datetime, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

# How long an invite link works, once (spec #1211 behaviour 8).
INVITE_LIFETIME = timedelta(days=14)


def new_token() -> str:
    return secrets.token_urlsafe(32)


class Invite(models.Model):
    """A link staff make for one email: opened once within 14 days, it makes that person's
    account, or sets a new password on the account they already have."""

    email = models.EmailField(help_text="Lower-cased: the account's sign-in name.")
    token = models.CharField(max_length=64, unique=True, default=new_token, editable=False)
    staff = models.BooleanField(
        default=False, help_text="Whether an account made from it is staff (the invite command)."
    )
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    made_at = models.DateTimeField(default=timezone.now)
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.email

    def is_open(self, now: datetime | None = None) -> bool:
        """Not used yet and younger than INVITE_LIFETIME."""
        at = now or timezone.now()
        return self.used_at is None and at < self.made_at + INVITE_LIFETIME
