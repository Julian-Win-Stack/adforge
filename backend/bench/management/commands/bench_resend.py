"""Send the saved request that drew a picture again, as the app sent it or with a small
edit, several times at once, and check each new picture (spec #1590). See bench/resend.py."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from bench import resend, sheet
from bench.safety import require_bench_allowed


class Command(BaseCommand):
    help = "Re-send the saved request for a picture, with any edits, several times at once."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("picture", type=int, help="The picture's id, as bench_list shows.")
        parser.add_argument("--label", required=True, help="The run's name, e.g. old or new.")
        parser.add_argument("--times", type=int, default=5, help="How many tries. Default 5.")
        parser.add_argument(
            "--replace",
            nargs=2,
            action="append",
            default=[],
            metavar=("OLD", "NEW"),
            help="Replace OLD, found exactly once in the prompt, with NEW. May be repeated.",
        )
        parser.add_argument("--append", help="Text added on a new line at the prompt's end.")
        parser.add_argument("--prompt-file", type=Path, help="Send this file's text as the prompt.")
        parser.add_argument(
            "--drop-picture",
            type=int,
            action="append",
            default=[],
            metavar="N",
            help="Leave out reference picture N (from 1, in the saved order). May be repeated.",
        )
        parser.add_argument(
            "--add-picture",
            nargs=2,
            action="append",
            default=[],
            metavar=("PATH", "LINE"),
            help="Send this picture file last, and add LINE about it at the prompt's end.",
        )
        parser.add_argument("--out", type=Path, required=True, help="Folder the run goes in.")

    def handle(self, *args: Any, **options: Any) -> None:
        require_bench_allowed()
        edits = resend.Edits(
            prompt_file=options["prompt_file"],
            replace=tuple((old, new) for old, new in options["replace"]),
            append=options["append"],
            drop=tuple(options["drop_picture"]),
            add=tuple((Path(path), line) for path, line in options["add_picture"]),
        )
        try:
            folder, run = resend.resend(
                options["picture"],
                label=options["label"],
                times=options["times"],
                edits=edits,
                out=options["out"],
            )
        except resend.Refused as refused:
            raise CommandError(str(refused)) from refused
        self.stdout.write(f"{folder}\n{sheet.summary(run)}")
