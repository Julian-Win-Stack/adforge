"""The email to a shop owner when the ads they picked are ready (spec #1787, ticket #1789).
`send_due` runs every minute from Celery beat (activity/tasks.py): it finds each chat's newest
round of picked ads (chat/ads_wait.py:latest_round) once the chat has shown a finished video
of each, and emails the chat's owner once. Its buttons open the videos themselves, with no
sign-in; its last line links to the chat, by the shop's own link when it came in by one, since
that account may have no password. No hook in the code that makes ads: everything is read from
what the app already saved.

No email goes for a chat with no owner or one the app's own people run (staff, the machine
key), for an owner on the app at that moment, for a round found more than LATE after it
was shown, or for rounds already finished when this first runs. Each of those is marked, so
nothing goes for it later. `Mailed` keeps each round to one send."""

from datetime import UTC, datetime, timedelta
from html import escape

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.auth import MACHINE_USERNAME
from accounts.emails import CouldNotSend, send_ads_ready
from chat.ad_links import link_made_by_app, link_unless_stopped, newest_shown
from chat.ads_wait import FINISHED, Round, latest_round
from chat.models import Attachment, Message, Session, SharedVideo
from chat.sharing import watch_link
from jobs import notices
from jobs.models import ProducedItem, Product

from .models import Mailed, Visit
from .timeline import LIVE

ADS_READY = "ads_ready"
# The row that says the first run is done: before it, rounds already finished were marked.
_FIRST_RUN = "ads_ready_first_run"
# A round found this long after the chat showed it (the worker was down) is marked, not mailed.
LATE = timedelta(minutes=60)
# How far back the task looks for finished videos. Older rounds are never mailed.
_LOOK_BACK = timedelta(days=1)

# Emails sent before this had the chat's address on their button (emailed_video): the end of
# the day, in California, that the button began to open the video.
_BUTTON_OPENED_CHAT_UNTIL = datetime(2026, 12, 24, 8, tzinfo=UTC)

CHANGE_ASK = "Want something changed?"
CHANGE_LINK = "Tell the agent in the chat"


def ready_email_to(owner: User | None) -> str | None:
    """The address a ready email to `owner` would go to, or None when none would: no owner,
    an inactive one, staff or the machine key, no address, the switch off, or no
    PUBLIC_APP_URL to link to. Whether the owner is on the app is left out: that is only
    known when the ads are ready."""
    if not settings.READY_EMAILS or not settings.PUBLIC_APP_URL:
        return None
    if owner is None or not owner.is_active or owner.is_staff:
        return None
    if owner.username == MACHINE_USERNAME or not owner.email:
        return None
    return str(owner.email)


def send_due(*, now: datetime | None = None) -> None:
    """Emails every owner whose round of picked ads finished and was not mailed or marked yet.
    On the first run only marks them, so nothing already past goes later."""
    now = now or timezone.now()
    first_run = _mark(None, _FIRST_RUN, "", sent=False)
    recent = ProducedItem.objects.filter(
        kind=FINISHED, created_at__gt=now - _LOOK_BACK, created_at__lte=now
    ).values("job__session")
    ready: list[tuple[Session, Round, str]] = []
    for session in Session.objects.filter(pk__in=recent).select_related("owner"):
        found = latest_round(session)
        if found is None or (finished := found.finished) is None or finished > now:
            continue
        ready.append((session, found, _key(session, found)))
    done = set(
        Mailed.objects.filter(kind=ADS_READY, key__in=[key for *_, key in ready]).values_list(
            "key", flat=True
        )
    )
    for session, found, key in ready:
        if key in done:
            continue
        owner = session.owner
        to = ready_email_to(owner)
        if first_run or to is None:
            _mark(owner, ADS_READY, key, sent=False)
            continue
        # A video is finished a while before the chat shows it: the agent looks at it first.
        videos = newest_shown(session, [ad.pk for ad in found.ads])
        if len(videos) < len(found.ads):
            continue
        shown = max(video.message.created_at for video in videos.values())
        if now - shown > LATE or _on_the_app(owner, now):
            _mark(owner, ADS_READY, key, sent=False)
            continue
        assert owner is not None
        if not _mark(owner, ADS_READY, key, sent=True):
            continue
        _send(session, found, list(videos.values()), to)


def _key(session: Session, found: Round) -> str:
    """The round's key: its chat and the newest pick's time (at most 80 characters)."""
    return f"{session.pk}:{found.since.timestamp():.6f}"


def _mark(user: User | None, kind: str, key: str, *, sent: bool) -> bool:
    """Records the email as mailed; False when it was already."""
    try:
        with transaction.atomic():
            Mailed.objects.create(user=user, kind=kind, key=key, sent=sent)
    except IntegrityError:
        return False
    return True


def emailed_video(session: Session) -> SharedVideo | None:
    """The link of the newest finished video the chat has shown, for whoever opens the chat's
    address signed out. Ready emails once had that address on their button, and a shop that came
    in by its own link has no password to sign in with. None unless its owner got such an email
    for this chat and has no password. It gives the video alone, not the chat."""
    owner = session.owner
    if owner is None or session.deleted_at is not None or owner.has_usable_password():
        return None
    if ready_email_to(owner) is None:
        return None
    mailed = Mailed.objects.filter(
        user=owner,
        kind=ADS_READY,
        sent=True,
        at__lt=_BUTTON_OPENED_CHAT_UNTIL,
        key__startswith=f"{session.pk}:",
    )
    if not mailed.exists():
        return None
    videos = newest_shown(
        session, session.jobs.filter(dropped_at=None).values_list("pk", flat=True)
    )
    if not videos:
        return None
    return link_unless_stopped(max(videos.values(), key=lambda video: video.message.seq))


def _on_the_app(owner: User | None, now: datetime) -> bool:
    """Whether `owner` has the app on screen: an open visit seen in the last LIVE."""
    if owner is None or not settings.ACTIVITY_RECORDING:
        return False
    return Visit.objects.filter(
        user=owner, ended_at__isnull=True, last_seen_at__gte=now - LIVE
    ).exists()


def _send(session: Session, found: Round, videos: list[Attachment], to: str) -> None:
    subject, text, html = email(session, found, videos)
    try:
        send_ads_ready(to, subject=subject, text=text, html=html)
    except CouldNotSend:
        notices.record(
            session,
            notices.READY_EMAIL_FAILED,
            f"Couldn't send the owner the email that their {len(found.ads)} ads are ready; "
            "it is not tried again.",
            Message.Level.PROBLEM,
        )


def email(session: Session, found: Round, videos: list[Attachment]) -> tuple[str, str, str]:
    """The ready email's subject, plain text and HTML, with a watch link for each video."""
    from outreach import shop_links  # The outreach app reads this one.

    count = len(videos)
    one = count == 1
    subject = "Your video ad is ready" if one else f"Your {count} video ads are ready"
    name = _product_name(found)
    for_ = f" for {name}" if name else ""
    first = f"Your video ad{for_} is ready." if one else f"Your {count} video ads{for_} are ready."
    base = settings.PUBLIC_APP_URL
    watch = [
        (
            "Watch your ad" if one else f"Watch ad {video.ad}",
            watch_link(base, link_made_by_app(video)),
        )
        for video in sorted(videos, key=lambda video: video.ad or 0)
    ]
    chat = f"{base.rstrip('/')}/chats/{session.pk}"
    if session.owner is not None:
        chat = shop_links.way_back(session.owner) or chat
    lines = "\n".join(f"{label}: {link}" for label, link in watch)
    text = f"{first}\n\n{lines}\n\n{CHANGE_ASK} {CHANGE_LINK}: {chat}\n"
    buttons = "".join(
        f'<p><a href="{escape(link)}" style="display:inline-block;padding:10px 18px;'
        "border-radius:8px;background:#1f1f1f;color:#ffffff;text-decoration:none;"
        f'font-weight:600">{escape(label)}</a></p>'
        for label, link in watch
    )
    html = (
        f"<p>{escape(first)}</p>{buttons}"
        f'<p>{escape(CHANGE_ASK)} <a href="{escape(chat)}">{escape(CHANGE_LINK)}</a>.</p>'
    )
    return subject, text, html


def _product_name(found: Round) -> str:
    """The name of the product the round's ads sell, or "" when it is unknown or they sell
    different ones."""
    products = {ad.product for ad in found.ads}
    if len(products) != 1:
        return ""
    name = Product.objects.filter(pk__in=products).values_list("product_name", flat=True).first()
    return (name or "").strip()
