"""The one check every bench command but the sheet makes before it starts."""

import os

from django.conf import settings
from django.core.management.base import CommandError


def require_bench_allowed() -> None:
    """Refuse unless this machine is set up for the bench: `BENCH_ALLOWED=1` is set, and the
    free-ad limit for shop accounts (`AD_LIMIT_FROM`, set only where shop owners use the app)
    is not."""
    if os.environ.get("BENCH_ALLOWED") != "1":
        raise CommandError("The bench runs only where BENCH_ALLOWED=1 is set.")
    if settings.AD_LIMIT_FROM:
        raise CommandError(
            "The bench never runs where shop owners use the app (AD_LIMIT_FROM is set)."
        )
