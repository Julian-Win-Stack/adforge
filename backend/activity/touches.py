"""Who is using the app right now, so a deploy waits for them (deploy/deploy.sh; Julian, Dec 22
2026: never switch within 5 minutes of anyone's click, scroll, tap or key). The page tells of
real input only (frontend/src/lastTouch.ts), so a tab left open holds nothing back. Staff count
too, unlike in the activity records (activity/recording.py), which this never adds to."""

from datetime import datetime, timedelta

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import cache
from django.utils import timezone

from .models import Touch
from .recording import viewer_id

# How long after a person's last touch the app counts as in use.
USING = timedelta(minutes=5)
KEPT = timedelta(days=1)
# Longer than the time between two of a waiting deploy's asks (deploy.sh:check_every).
DEPLOY_WAITS = timedelta(minutes=3)
_DEPLOY_WAITS = "a-deploy-waits"
MOST_NAMED = 5


def touched(
    user: AbstractBaseUser | AnonymousUser | None, page: object, *, now: datetime | None = None
) -> None:
    """Someone clicked, scrolled, tapped or typed: an account, on whichever tab, or a visitor
    with no account, told apart by the random id of their page load."""
    now = now or timezone.now()
    if isinstance(user, User):
        who, kind = f"user:{user.pk}", Touch.Kind.STAFF if user.is_staff else Touch.Kind.SHOP
    elif plain := viewer_id(page):
        who, kind = f"page:{plain}", Touch.Kind.VISITOR
    else:
        return
    _, new = Touch.objects.update_or_create(who=who, defaults={"kind": kind, "at": now})
    if new:
        Touch.objects.filter(at__lt=now - KEPT).delete()


def lately(*, now: datetime | None = None) -> tuple[int, str]:
    """How many people used the app in the last 5 minutes, and that in words for the deploy's
    log, which names nobody."""
    now = now or timezone.now()
    people = list(Touch.objects.filter(at__gt=now - USING).order_by("-at"))
    if not people:
        return 0, "nobody used the app in the last 5 minutes"
    named = [f"{Touch.Kind(one.kind).label} {_ago(now - one.at)}" for one in people[:MOST_NAMED]]
    if len(people) > MOST_NAMED:
        named.append(f"{len(people) - MOST_NAMED} more")
    count = "1 person" if len(people) == 1 else f"{len(people)} people"
    return len(people), f"{count} used the app in the last 5 minutes ({', '.join(named)})"


def deploy_asks() -> None:
    """A deploy just asked who is here, so it waits to restart: AdForge starts no ad by itself
    for a while (outreach/automatic_ads.py), or it could wait forever."""
    cache.set(_DEPLOY_WAITS, True, timeout=DEPLOY_WAITS.total_seconds())


def deploy_waits() -> bool:
    return bool(cache.get(_DEPLOY_WAITS))


def _ago(gone: timedelta) -> str:
    seconds = max(0, int(gone.total_seconds()))
    return f"{seconds} s ago" if seconds < 60 else f"{seconds // 60} min ago"
