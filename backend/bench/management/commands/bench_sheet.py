"""Lay two or more bench runs side by side in one picture and print a line per run
(spec #1590). See bench/sheet.py."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from bench import sheet


class Command(BaseCommand):
    help = "Write one JPEG with a labelled row per run, and print each run's summary line."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("runs", nargs="+", type=Path, help="Run folders, top row first.")
        parser.add_argument(
            "--out", type=Path, help="The JPEG to write. Default: sheet.jpg beside the first run."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        runs: list[Path] = options["runs"]
        missing = [str(run) for run in runs if not (run / "run.json").is_file()]
        if missing:
            raise CommandError(f"Not a run folder: {', '.join(missing)}")
        out = options["out"] or runs[0].parent / "sheet.jpg"
        written, lines = sheet.sheets(runs, out)
        self.stdout.write("\n".join([*lines, *(str(path) for path in written)]))
