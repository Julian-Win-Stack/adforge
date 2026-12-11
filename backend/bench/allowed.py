"""Where the test bench may run: never on a machine that serves shop owners (spec #1590)."""

import os

from django.conf import settings
from django.core.management.base import CommandError


def refuse_unless_allowed() -> None:
    """Raise CommandError unless BENCH_ALLOWED=1 is set and the free-ad limit for shop
    accounts (AD_LIMIT_FROM, set only on the live machine) is off."""
    if os.environ.get("BENCH_ALLOWED") != "1":
        raise CommandError(
            "The test bench runs only where BENCH_ALLOWED=1 is set: on a developer machine "
            "or a cloud coding container, never a machine shop owners use."
        )
    if settings.AD_LIMIT_FROM:
        raise CommandError(
            "AD_LIMIT_FROM is set, so this machine serves shop owners: the test bench "
            "doesn't run here."
        )
