import secrets
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth.models import User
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


class SignUpLink(models.Model):
    """The one shared link (spec #1491): anyone who opens it makes their own account, any
    number of times, until staff make a new one, which turns this one off. No expiry."""

    token = models.CharField(max_length=64, unique=True, default=new_token, editable=False)
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    made_at = models.DateTimeField(default=timezone.now)
    turned_off_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["turned_off_at"],
                condition=models.Q(turned_off_at__isnull=True),
                name="one_live_sign_up_link",
                nulls_distinct=False,
            )
        ]

    def __str__(self) -> str:
        return f"sign-up link from {self.made_at:%Y-%m-%d}"


class SignUp(models.Model):
    """Who made an account through which shared link, and when."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sign_up"
    )
    link = models.ForeignKey(SignUpLink, on_delete=models.PROTECT, related_name="sign_ups")
    at = models.DateTimeField(default=timezone.now)
    confirmed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the person opened the link we emailed them (or reset their password). "
        "Until then the account can't sign in.",
    )

    def __str__(self) -> str:
        return f"{self.user} via {self.link}"


def email_confirmed(user: User) -> bool:
    """Only an account made through the shared sign-up link starts unconfirmed (ticket
    #1493); staff-made accounts, and every account older than confirming, are confirmed."""
    return not SignUp.objects.filter(user=user, confirmed_at=None).exists()


def confirm_email(user: User) -> None:
    SignUp.objects.filter(user=user, confirmed_at=None).update(confirmed_at=timezone.now())
