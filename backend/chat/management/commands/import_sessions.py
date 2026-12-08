"""Import sessions that `export_sessions` wrote on another deployment (#1394). See
chat/session_import.py, and docs/azure.md "Moving chats between deployments"."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from chat import session_import


class Command(BaseCommand):
    help = "Import the sessions and files in a folder `export_sessions` wrote. Dry run first."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("folder", type=Path, help="The folder `export_sessions` wrote.")
        parser.add_argument(
            "--dry-run", action="store_true", help="Say what would be imported; write nothing."
        )
        parser.add_argument(
            "--owner", help="Give every session to the account with this email, not its own."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            planned = session_import.plan(options["folder"], owner_email=options["owner"])
        except session_import.Refused as refused:
            raise CommandError(f"{refused} Nothing was written.") from refused
        self.stdout.write(planned.summary())
        if options["dry_run"]:
            self.stdout.write("Dry run: Nothing was written.")
            return
        try:
            made = session_import.run(planned)
        except session_import.Refused as refused:
            raise CommandError(f"{refused} Nothing was written.") from refused
        self.stdout.write(f"Imported {len(made)} session(s).")
