"""List a saved chat's ads, scenes, pictures and clips with the picture check's verdicts
(spec #1590). See bench/listing.py."""

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from bench import listing
from bench.safety import require_bench_allowed


class Command(BaseCommand):
    help = "List a chat's ads, scenes, starting and end pictures and clips, with verdicts."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("session", help="The chat's session id.")
        parser.add_argument(
            "--flagged",
            action="store_true",
            help="Only pictures the picture check failed on the product looking the same.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        require_bench_allowed()
        self.stdout.write(listing.listing(options["session"], flagged=options["flagged"]))
