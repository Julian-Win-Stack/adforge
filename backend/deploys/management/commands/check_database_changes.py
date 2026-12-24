import sys
from typing import Any

from django.core.management.base import BaseCommand

from deploys import database_changes


class Command(BaseCommand):
    help = (
        "Says, for each database change not yet applied, whether the code already running can "
        "live with it. Changes nothing. Exits 0 when all are safe, 1 when one is not, and 2 "
        "when it couldn't tell."
    )
    requires_system_checks = []

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            verdicts = database_changes.judge(*database_changes.waiting())
        except Exception as error:
            # Only the kind of error: a failed connection's text names the database's address.
            self.stdout.write(f"Couldn't check the database changes ({type(error).__name__}).")
            sys.exit(2)
        if not verdicts:
            self.stdout.write("No database changes to apply.")
            return
        for verdict in verdicts:
            if verdict.safe:
                self.stdout.write(f"Safe beside the running code: {verdict.name}")
            else:
                reasons = "; ".join(verdict.reasons)
                self.stdout.write(f"Not safe beside the running code: {verdict.name}: {reasons}")
        unsafe = sum(not verdict.safe for verdict in verdicts)
        self.stdout.write(f"Database changes to apply: {len(verdicts)}. Not safe: {unsafe}.")
        if unsafe:
            sys.exit(1)
