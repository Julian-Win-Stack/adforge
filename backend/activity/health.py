"""The app's health page (spec #1830 A9), `GET /api/health/`, for an outside uptime checker
(UptimeRobot, every 5 minutes; docs/azure.md). When the app is down nothing inside it can
email anyone, so the checker emails staff when this page isn't OK.

It answers 200 "OK" when every check passes, else 503 with one plain line per failed check.
No sign-in, never cached, and never a hostname, key, address or anyone's data."""

import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from accounts.emails import LAST_FAILED, LAST_SENT

# The worker saves its time here every minute (activity/tasks.py:check_in).
WORKER_SEEN = "health:worker-seen"
WORKER_LATE = timedelta(minutes=3)
# After the web process starts, this long may pass with no check-in from the worker.
START_GRACE = timedelta(minutes=5)
DISK_FREE_LEAST = 0.15
MAIL_FAILED_WITHIN = timedelta(minutes=60)

_STARTED = time.monotonic()


def checked_in(now: datetime | None = None) -> None:
    """The worker's minute check-in."""
    cache.set(WORKER_SEEN, (now or timezone.now()).isoformat(), None)


def _when(key: str) -> datetime | None:
    try:
        raw = cache.get(key)
        return datetime.fromisoformat(raw) if isinstance(raw, str) else None
    except Exception:
        return None


def _existing(path: Path) -> Path:
    """`path`, or its nearest folder that exists: the disk it will be on."""
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def _minutes(length: timedelta) -> str:
    minutes = int(length.total_seconds() // 60)
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def problems(now: datetime | None = None, *, started: float | None = None) -> list[str]:
    """What is wrong, one plain line each; none when the app is healthy."""
    now = now or timezone.now()
    found: list[str] = []
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        found.append("database: doesn't answer")
    up_for = timedelta(seconds=time.monotonic() - (_STARTED if started is None else started))
    seen = _when(WORKER_SEEN)
    if seen is None:
        if up_for > START_GRACE:
            found.append("worker: no check-in yet")
    elif now - seen > WORKER_LATE:
        found.append(f"worker: last check-in {_minutes(now - seen)} ago")
    try:
        disk = shutil.disk_usage(_existing(Path(settings.MEDIA_ROOT)))
        free = disk.free / disk.total
    except OSError:
        found.append("disk: can't be read")
    else:
        if free <= DISK_FREE_LEAST:
            found.append(f"disk: {free:.0%} free")
    failed, sent = _when(LAST_FAILED), _when(LAST_SENT)
    if failed is not None and (sent is None or failed > sent) and now - failed < MAIL_FAILED_WITHIN:
        found.append(f"email: the last send failed {_minutes(now - failed)} ago")
    return found


@never_cache
@require_safe
def health(request: HttpRequest) -> HttpResponse:
    found = problems()
    if not found:
        return HttpResponse("OK", content_type="text/plain")
    return HttpResponse("\n".join(found) + "\n", content_type="text/plain", status=503)
