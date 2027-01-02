"""The emails the app sends: confirm your email and reset your password (ticket #1493), a
shop's ask for more ads to staff (spec #1535), a shop's payment emails (spec #1544), and the
owner's ads-ready email (spec #1787). They
go through Resend's SMTP when RESEND_API_KEY is set (adforge/settings.py), and are printed
otherwise."""

import logging
from dataclasses import dataclass
from email.message import MIMEPart
from html import escape

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives, send_mail
from django.core.validators import validate_email
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from . import ad_limit
from .models import CONFIRM_LIFETIME, MoreAdsAsk, PendingSignUp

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
# When the app last sent an email, and last failed to, for the health page (activity/health.py).
LAST_SENT = "accounts:mail-last-sent"
LAST_FAILED = "accounts:mail-last-failed"


@dataclass(frozen=True)
class EmailVideo:
    """A video an email to staff shows: a still in its text, and the file attached, which a
    phone's mail app plays at a tap. `data` is None for a file too big to attach."""

    name: str
    data: bytes | None
    still: bytes

    @property
    def line(self) -> str:
        if self.data is None:
            return "The video is too big to attach. Watch it in the chat."
        return "The video is attached. Tap it to play."


class CouldNotSend(Exception):
    """The mail server refused or couldn't be reached; it is logged already."""


def _noted(sent: bool) -> None:
    """Keeps when the app last sent an email, or failed to, for the health page."""
    try:
        cache.set(LAST_SENT if sent else LAST_FAILED, timezone.now().isoformat(), None)
    except Exception:
        logger.exception("Couldn't keep the time of the last email")


def _send_mail(*args: object, **kwargs: object) -> None:
    """send_mail, noting whether it went."""
    try:
        send_mail(*args, **kwargs)  # type: ignore[arg-type]
    except Exception:
        _noted(False)
        raise
    _noted(True)


def _not_sent(which: str, to: str, why: str) -> None:
    """Tells staff, once a Pacific day, that a sign-up confirm or password reset email
    couldn't go (spec #1830 A8)."""
    # Imported here: the stuck alerts send through this module.
    from activity import stuck_alerts

    try:
        stuck_alerts.mail_not_sent(which, to, why)
    except Exception:
        logger.exception("Couldn't tell staff that a %s email couldn't be sent", which)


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


class _PasswordLinks(PasswordResetTokenGenerator):
    """Django's reset tokens, but a first password's one outlives a sign-in: a shop's own link
    (ADR 0055) signs in at every open, which would end the link we mailed."""

    key_salt = PasswordResetTokenGenerator.key_salt

    def _make_hash_value(self, user: User, timestamp: int) -> str:
        if user.has_usable_password():
            return super()._make_hash_value(user, timestamp)
        return f"{user.pk}{user.password}first{timestamp}{user.email}"


password_links = _PasswordLinks()


def user_of_reset_link(uid: str, token: str) -> User | None:
    """The account a reset link is for, while it works: within PASSWORD_RESET_TIMEOUT and
    until the password changes or, once the account has one, the person signs in."""
    try:
        pk = force_str(urlsafe_base64_decode(uid))
    except ValueError:
        return None
    user = User.objects.filter(pk=pk, is_active=True).first() if pk.isdigit() else None
    if user is None or not password_links.check_token(user, token):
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
    link = f"{base.rstrip('/')}/reset/{uid}/{password_links.make_token(user)}"
    first = not user.has_usable_password()  # A shop's own link's account (ADR 0055).
    _send(
        "reset",
        user.email,
        subject="Set your AdForge password" if first else "Reset your AdForge password",
        line="Choose a password for AdForge:" if first else "Choose a new password for AdForge:",
        link=link,
    )


def _staff_addresses() -> list[str]:
    """Who gets the emails to staff: STAFF_ALERTS_TO alone when it is set, so a person with
    several staff accounts gets one copy, else every active staff account with an email."""
    if settings.STAFF_ALERTS_TO:
        try:
            validate_email(settings.STAFF_ALERTS_TO)
        except ValidationError:
            # Alerts are marked as sent before they go, so a typo here must not lose them.
            logger.error("STAFF_ALERTS_TO isn't one email address; mailing the staff accounts")
        else:
            return [settings.STAFF_ALERTS_TO]
    return list(
        User.objects.filter(is_staff=True, is_active=True)
        .exclude(email="")
        .order_by("pk")
        .values_list("email", flat=True)
    )


def send_to_staff(*, subject: str, lines: list[str], video: EmailVideo | None = None) -> None:
    """Emails staff (_staff_addresses), with `video` under the lines when given. Outside the
    daily limits above: the app owner must get these, so one that won't go with its video goes
    without. A failure is logged, not raised."""
    staff = _staff_addresses()
    if not staff:
        return
    text = "\n\n".join(lines) + "\n"
    html = "".join(f"<p>{escape(line)}</p>" for line in lines)
    for to in staff:
        if video is not None:
            try:
                _with_video(subject, text, html, to, video).send(using="with_video")
            except Exception:
                logger.exception("Couldn't send the staff email %r with its video", subject)
            else:
                _noted(True)
                continue
        try:
            _send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [to], html_message=html)
        except Exception:
            logger.exception("Couldn't send the staff email %r", subject)


def _with_video(
    subject: str, text: str, html: str, to: str, video: EmailVideo
) -> EmailMultiAlternatives:
    """The email with the video's still at the end of its text, and the video attached."""
    message = EmailMultiAlternatives(
        subject, f"{text}\n{video.line}\n", settings.DEFAULT_FROM_EMAIL, [to]
    )
    message.attach_alternative(
        f"{html}<p>{escape(video.line)}</p>"
        '<p><img src="cid:still" width="240" alt="The start of the video"></p>',
        "text/html",
    )
    still = MIMEPart()
    still.set_content(
        video.still, "image", "jpeg", disposition="inline", filename="still.jpg", cid="<still>"
    )
    message.attach(still)
    if video.data is not None:
        message.attach(video.name, video.data, "video/mp4")
    return message


def send_to_shop(to: str, *, subject: str, body: str) -> None:
    """Sends a shop an email about its payment: a receipt or a failed charge. Outside the
    limits above, which must never hold one back; counted against DAILY_LIMIT, so the
    confirm emails stay under Resend's daily cap. A failure is logged, not raised."""
    html = "".join(f"<p>{escape(line)}</p>" for line in body.split("\n") if line.strip())
    try:
        _send_mail(subject, body + "\n", settings.DEFAULT_FROM_EMAIL, [to], html_message=html)
    except Exception:
        logger.exception("Couldn't send %s the email %r", to, subject)
        return
    day = f"accounts:mailed-on:{timezone.now():%Y-%m-%d}"
    cache.add(day, 0, _A_DAY_AND_MORE)
    cache.incr(day)


def send_ads_ready(to: str, *, subject: str, text: str, html: str) -> None:
    """Sends a shop owner the email that their picked ads are ready (spec #1787). Not held
    back by the limits above, like send_to_shop; counted against DAILY_LIMIT, so the confirm
    emails stay under Resend's daily cap. Raises CouldNotSend when the mail server fails."""
    try:
        _send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [to], html_message=html)
    except Exception as failed:
        logger.exception("Couldn't send an owner the email %r", subject)
        raise CouldNotSend from failed
    day = f"accounts:mailed-on:{timezone.now():%Y-%m-%d}"
    cache.add(day, 0, _A_DAY_AND_MORE)
    cache.incr(day)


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
            _not_sent(kind, to, f"today's limit of {limit} emails is spent")
            raise CouldNotSend
    ignore = "If this wasn't you, ignore this email."
    text = f"{line}\n\n{link}\n\n{ignore}\n"
    html = (
        f"<p>{escape(line)}</p>"
        f'<p><a href="{escape(link)}">{escape(link)}</a></p>'
        f"<p>{escape(ignore)}</p>"
    )
    try:
        _send_mail(subject, text, settings.DEFAULT_FROM_EMAIL, [to], html_message=html)
    except Exception as failed:
        for spent, _ in counted:
            cache.decr(spent)
        cache.delete(minute)
        logger.exception("Couldn't send the %s email", kind)
        _not_sent(kind, to, f"the mail server failed: {failed}")
        raise CouldNotSend from failed


def send_more_ads_email(base: str, ask: MoreAdsAsk, row: ad_limit.Person, chat_left: int) -> None:
    """Tells staff (_staff_addresses), one email each, that a shop asked
    for more ads, with Reply-To the shop. Not held to the daily limits: an account has one
    open ask at a time, and staff must hear of every one; each is still counted against
    DAILY_LIMIT, so the confirm emails stay under Resend's daily cap. `chat_left` is what
    the shop can still start in the chat it asked from. Raises CouldNotSend when any
    could not be sent."""
    to = _staff_addresses()
    if not to:
        logger.error("No staff account has an email; an ask for more ads went to no one")
        return
    asker = ask.user.email
    site = base.rstrip("/")
    chat = ask.session
    chat_line = (
        "Chat: (deleted)"
        if chat is None
        else f"Chat: {chat.name or 'New chat'}\n{site}/chats/{chat.pk}"
    )
    lines = [
        f"{asker} asked for more ads.",
        "",
        f"Ads started: {row.ads_started}",
        f"Ads left in this chat: {chat_left}",
        f"Spent: ${row.spent:.2f} of ${row.ceiling:.2f}",
        "",
        chat_line,
        "",
        f"Add free ads: {site}/people",
        "Reply to this email to answer them.",
    ]
    text = "\n".join(lines) + "\n"
    html = "".join(f"<p>{escape(line)}</p>" if line else "" for line in text.split("\n"))
    failed = False
    for address in to:
        message = EmailMultiAlternatives(
            f"{asker} asked for more ads",
            text,
            settings.DEFAULT_FROM_EMAIL,
            [address],
            reply_to=[asker],
        )
        message.attach_alternative(html, "text/html")
        try:
            message.send()
        except Exception:
            _noted(False)
            logger.exception("Couldn't send %s the ask for more ads from %s", address, asker)
            failed = True
            continue
        _noted(True)
        day = f"accounts:mailed-on:{timezone.now():%Y-%m-%d}"
        cache.add(day, 0, _A_DAY_AND_MORE)
        cache.incr(day)
    if failed:
        raise CouldNotSend
