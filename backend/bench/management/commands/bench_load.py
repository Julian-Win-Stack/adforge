"""Load a set of saved chats into the local bench database (spec #1590). See bench/sets.py."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from bench import sets
from bench.allowed import refuse_unless_allowed


class Command(BaseCommand):
    help = (
        "Load a set that bench_save wrote into the local database, which must hold no chat "
        "(everything else in it is replaced), and the file store; then run migrate."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("folder", type=Path, help="The set's folder.")

    def handle(self, *args: Any, **options: Any) -> None:
        refuse_unless_allowed()
        try:
            loaded = sets.load(options["folder"])
        except sets.Refused as refused:
            raise CommandError(str(refused)) from refused
        self.stdout.write(f"Loaded {len(loaded)} chat(s):")
        for one in loaded:
            self.stdout.write(f"{one.id}  {one.name or 'Untitled'}")
