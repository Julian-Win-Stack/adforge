"""Download a chat from a test machine as a set (ticket #1598). See bench/download.py."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from bench import download, sets
from bench.safety import require_bench_allowed


class Command(BaseCommand):
    help = (
        "Download a chat from a test machine over its own address with ADFORGE_MACHINE_KEY, "
        "and unpack it into a new folder as a set bench_load loads."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "address", help="The machine's app address, e.g. https://<SITE_ADDRESS>."
        )
        parser.add_argument("session", help="The chat's id.")
        parser.add_argument("folder", type=Path, help="A new, empty folder to unpack the set to.")
        parser.add_argument("--no-clips", action="store_true", help="Leave video files out.")
        parser.add_argument(
            "--while-working",
            action="store_true",
            help="Take the chat even while it is working; the manifest says it was.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        require_bench_allowed()
        address = options["address"]
        try:
            fetched = download.fetch(
                address,
                options["session"],
                options["folder"],
                clips=not options["no_clips"],
                while_working=options["while_working"],
            )
        except download.KeyRefused as refused:
            raise CommandError(
                f"The machine key for {address} is missing or wrong: set "
                f"{download.MACHINE_KEY} to that machine's key."
            ) from refused
        except sets.Refused as refused:
            raise CommandError(str(refused)) from refused
        self.stdout.write(
            f"Fetched {fetched.bytes:,} bytes in {fetched.seconds:.1f} s into {options['folder']}."
        )
