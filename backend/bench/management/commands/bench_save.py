"""Save chosen chats as a set for the test bench (spec #1590). See bench/sets.py."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from bench import sets
from bench.allowed import refuse_unless_allowed


class Command(BaseCommand):
    help = (
        "Save chosen chats, with every row and file they need, as a set in a new folder that "
        "bench_load can load after later migrations."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("folder", type=Path, help="A new, empty folder to write the set to.")
        parser.add_argument(
            "--session",
            action="append",
            dest="sessions",
            required=True,
            help="A chat's id; give it again for more.",
        )
        parser.add_argument(
            "--no-clips",
            action="store_true",
            help="Leave video files out, for a set used only for pictures.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        refuse_unless_allowed()
        try:
            manifest = sets.save(
                options["folder"], options["sessions"], clips=not options["no_clips"]
            )
        except sets.Refused as refused:
            raise CommandError(str(refused)) from refused
        self.stdout.write(sets.saved_report(manifest, options["folder"]))
