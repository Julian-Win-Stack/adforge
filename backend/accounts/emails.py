"""The two emails the app sends (ticket #1493): confirm your email, and reset your password.
They go through Resend's SMTP when RESEND_API_KEY is set (adforge/settings.py), and are
printed otherwise."""

import logging
from datetime import timedelta
from html import escape

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.core import signing
from django.core.cache import cache
from django.core.mail import send_mail
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

logger = logging.getLogger(__name__)

# How long a confirm link works.
CONFIRM_LIFETIME = timedelta(days=3)
_CONFIRM_SALT = "accounts.confirm-email"
# At most one email of each kind a minute to the same address.
_ONE_PER = 60

COULD_NOT_SEND = "Couldn't send the email. Try again in a minute."


class CouldNotSend(Exception):
    """The mail server refused or couldn't be reached; it is logged already."""


def confirm_token(user: User) -> str:
    return signing.dumps(user.pk, salt=_CONFIRM_SALT)


def user_of_confirm_token(token: str) -> User | None:
    """The account a confirm link is for, or None when it is mangled or older than
    CONFIRM_LIFETIME."""
    try:
        pk = signing.loads(token, salt=_CONFIRM_SALT, max_age=CONFIRM_LIFETIME)
    except signing.BadSignature:  # SignatureExpired is one too.
        return None
    return User.objects.filter(pk=pk, is_active=True).first()


def user_of_reset_link(uid: str, token: str) -> User | None:
    """The account a reset link is for, while it works: within PASSWORD_RESET_TIMEOUT and
    until the password changes or the person signs in."""
    try:
        pk = force_str(urlsafe_base64_decode(uid))
    except ValueError:
        return None
    user = User.objects.filter(pk=pk, is_active=True).first() if pk.isdigit() else None
    if user is None or not default_token_generator.check_token(user, token):
        return None
    return user


def send_confirm_email(base: str, user: User) -> None:
    link = f"{base.rstrip('/')}/confirm/{confirm_token(user)}"
    _send(
        "confirm",
        user,
        subject="Confirm your email for AdForge",
        line="Confirm your email to start using AdForge:",
        link=link,
    )


def send_reset_email(base: str, user: User) -> None:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    link = f"{base.rstrip('/')}/reset/{uid}/{default_token_generator.make_token(user)}"
    _send(
        "reset",
        user,
        subject="Reset your AdForge password",
        line="Choose a new password for AdForge:",
        link=link,
    )


def _send(kind: str, user: User, *, subject: str, line: str, link: str) -> None:
    """Sends one email unless one of this kind went to the address in the last minute.
    Raises CouldNotSend when the mail server fails; that try doesn't count to the minute."""
    once_a_minute = f"accounts:mailed:{kind}:{user.email}"
    if not cache.add(once_a_minute, True, _ONE_PER):
        return
    ignore = "If this wasn't you, ignore this email."
    text = f"{line}\n\n{link}\n\n{ignore}\n"
    html = (
        f"<p>{escape(line)}</p>"
        f'<p><a href="{escape(link)}">{escape(link)}</a></p>'
        f"<p>{escape(ignore)}</p>"
    )
    try:
        send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [user.email], html_message=html)
    except Exception as failed:
        cache.delete(once_a_minute)
        logger.exception("Couldn't send the %s email", kind)
        raise CouldNotSend from failed
