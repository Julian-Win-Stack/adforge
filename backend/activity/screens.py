"""Screen recordings of shop owners using the app: the page sends what was on screen in parts
of a few seconds (frontend/src/screenKeeper.ts), and staff watch them on Activity, where their
own sign-in loads the pictures and videos in them. Kept KEPT_DAYS days.

The page masks every text box before anything is sent. Never staff, nor a shared video's page."""

import gzip
import re
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser, User
from django.db.models import Sum
from django.utils import timezone

from adforge import monitoring

from . import recording
from .models import ScreenPart

KEPT_DAYS = 30
# The most one part may be, as sent. The first part of a long chat is the biggest.
BIGGEST_PART = 10_000_000
# The most kept from one account in a day, so no account can fill the disk.
MOST_A_DAY = 300_000_000
_PAGE = re.compile(r"[A-Za-z0-9-]{1,64}")
_GZIP = b"\x1f\x8b"


def keep(user: AbstractBaseUser | AnonymousUser, page: str, number: str, data: bytes) -> None:
    """Keep one part of a recording. A part sent again changes nothing; one that is too big or
    past the account's day is dropped, and Sentry is told."""
    if not settings.SCREEN_RECORDINGS or not recording.records(user):
        return
    assert isinstance(user, User)
    if not _PAGE.fullmatch(page) or not re.fullmatch(r"[0-9]{1,9}", number) or not data:
        return
    with recording.never_breaks("screen"):
        since = timezone.now() - timedelta(days=1)
        today = ScreenPart.objects.filter(user=user, at__gt=since).aggregate(all=Sum("size"))
        if len(data) > BIGGEST_PART or (today["all"] or 0) + len(data) > MOST_A_DAY:
            monitoring.failed("screen_part_dropped", f"{len(data)} bytes, account {user.pk}")
            return
        kept = data if data.startswith(_GZIP) else gzip.compress(data)
        ScreenPart.objects.bulk_create(
            [ScreenPart(user=user, page=page, number=int(number), data=kept, size=len(kept))],
            ignore_conflicts=True,
        )


def parts(user_id: int, page: str) -> list[dict[str, Any]]:
    """One recording's parts, in order."""
    found = ScreenPart.objects.filter(user_id=user_id, page=page).order_by("number")
    return [{"number": number, "at": at} for number, at in found.values_list("number", "at")]


def delete_old() -> int:
    """Delete the parts kept more than KEPT_DAYS days; how many went."""
    old = ScreenPart.objects.filter(at__lt=timezone.now() - timedelta(days=KEPT_DAYS))
    return old.delete()[0]
