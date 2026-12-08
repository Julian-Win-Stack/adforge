"""Export sessions to a folder, to import them into another deployment (#1394). See
chat/session_export.py, and docs/azure.md "Moving chats between deployments"."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from chat import session_export


class Command(BaseCommand):
    help = "Export an account's sessions, or sessions by id, with their files, to a new folder."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("folder", type=Path, help="A new, empty folder to write to.")
        chosen = parser.add_mutually_exclusive_group(required=True)
        chosen.add_argument("--email", help="Export every session of the account with this email.")
        chosen.add_argument(
            "--session",
            action="append",
            dest="sessions",
            help="A session id; give it again for more.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            manifest = session_export.export(
                options["folder"], email=options["email"], session_ids=options["sessions"]
            )
        except ValueError as refused:
            raise CommandError(str(refused)) from refused
        self.stdout.write(session_export.report(manifest))
