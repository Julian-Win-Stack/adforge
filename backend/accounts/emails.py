"""The two emails the app sends (ticket #1493): confirm your email, and reset your password.
They go through Resend's SMTP when RESEND_API_KEY is set (adforge/settings.py), and are
printed otherwise."""

import logging
from html import escape

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.core import signing
from django.core.cache import cache
from django.core.mail import send_mail
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from .models import CONFIRM_LIFETIME, PendingSignUp

logger = logging.getLogger(__name__)

_CONFIRM_SALT = "accounts.confirm-email"
# At most one email of each kind a minute to the same address.
_ONE_PER = 60
# At most this many emails a day from the whole app, under Resend's free 100, so one person
# asking over and over can't use up the day and stop everyone's confirm emails.
DAILY_LIMIT = 90
# At most this many emails a day to one address, of both kinds together.
DAILY_LIMIT_PER_ADDRESS = 10
_A_DAY_AND_MORE = 2 * 24 * 60 * 60

COULD_NOT_SEND = "Couldn't send the email. Try again in a minute."


class CouldNotSend(Exception):
    """The mail server refused or couldn't be reached; it is logged already."""


def confirm_token(pending: PendingSignUp) -> str:
    return signing.dumps(pending.pk, salt=_CONFIRM_SALT)


def pending_of_confirm_token(token: str) -> PendingSignUp | None:
    """The sign-up a confirm link is for, or None when the link is mangled, older than
    CONFIRM_LIFETIME, or its sign-up is gone (confirmed, or another one for the same email
    was)."""
    try:
        pk = signing.loads(token, salt=_CONFIRM_SALT, max_age=CONFIRM_LIFETIME)
    except signing.BadSignature:  # SignatureExpired is one too.
        return None
    if not isinstance(pk, int):
        return None
    return PendingSignUp.objects.filter(pk=pk).first()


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


def send_confirm_email(base: str, pending: PendingSignUp, *, new: bool = False) -> None:
    """`new`: the sign-up was just made, and its link is the only way in, so it goes even
    within the minute (the daily limits still hold)."""
    link = f"{base.rstrip('/')}/confirm/{confirm_token(pending)}"
    _send(
        "confirm",
        pending.email,
        subject="Confirm your email for AdForge",
        line="Confirm your email to start using AdForge:",
        link=link,
        once_a_minute=not new,
    )


def send_reset_email(base: str, user: User) -> None:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    link = f"{base.rstrip('/')}/reset/{uid}/{default_token_generator.make_token(user)}"
    _send(
        "reset",
        user.email,
        subject="Reset your AdForge password",
        line="Choose a new password for AdForge:",
        link=link,
    )


def send_to_staff(*, subject: str, lines: list[str]) -> None:
    """Emails every active staff account that has an email. Outside the daily limits above:
    these are rare, and the app owner must get them. A failure is logged, not raised."""
    staff = list(
        User.objects.filter(is_staff=True, is_active=True)
        .exclude(email="")
        .values_list("email", flat=True)
    )
    if not staff:
        return
    text = "\n\n".join(lines) + "\n"
    html = "".join(f"<p>{escape(line)}</p>" for line in lines)
    for to in staff:
        try:
            send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [to], html_message=html)
        except Exception:
            logger.exception("Couldn't send the staff email %r", subject)


def _send(
    kind: str, to: str, *, subject: str, line: str, link: str, once_a_minute: bool = True
) -> None:
    """Sends one email, unless `once_a_minute` and one of this kind went to the address in
    the last minute. Raises CouldNotSend when the mail server fails or a daily limit is
    spent; such a try doesn't count."""
    minute = f"accounts:mailed:{kind}:{to}"
    if not cache.add(minute, True, _ONE_PER) and once_a_minute:
        return
    day = f"accounts:mailed-on:{timezone.now():%Y-%m-%d}"
    counted = [(day, DAILY_LIMIT), (f"{day}:{to}", DAILY_LIMIT_PER_ADDRESS)]
    for at, (count, limit) in enumerate(counted):
        cache.add(count, 0, _A_DAY_AND_MORE)
        if cache.incr(count) > limit:
            for spent, _ in counted[: at + 1]:
                cache.decr(spent)
            cache.delete(minute)
            logger.error("Today's limit of %s emails is spent; refused a %s email", limit, kind)
            raise CouldNotSend
    ignore = "If this wasn't you, ignore this email."
    text = f"{line}\n\n{link}\n\n{ignore}\n"
    html = (
        f"<p>{escape(line)}</p>"
        f'<p><a href="{escape(link)}">{escape(link)}</a></p>'
        f"<p>{escape(ignore)}</p>"
    )
    try:
        send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [to], html_message=html)
    except Exception as failed:
        for spent, _ in counted:
            cache.decr(spent)
        cache.delete(minute)
        logger.exception("Couldn't send the %s email", kind)
        raise CouldNotSend from failed
