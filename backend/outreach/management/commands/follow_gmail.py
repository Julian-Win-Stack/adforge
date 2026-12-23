"""Read the connected Gmail accounts for as long as it runs. See outreach/gmail_follower.py."""

import signal
import sys
from typing import Any

from django.core.management.base import BaseCommand

from outreach import gmail_follower


class Command(BaseCommand):
    help = "Take in new outreach emails of every connected Gmail account, as they arrive."

    def handle(self, *args: Any, **options: Any) -> None:
        # As a container's first program it would not stop when asked to without this.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        gmail_follower.follow_all()
