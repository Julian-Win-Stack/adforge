"""Continue copies of a chat that waits at its Ideas card with the checked-out code, filming
off (spec #1590). See bench/continue_from_ideas.py."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from bench import continue_from_ideas, sheet
from bench.safety import require_bench_allowed


def _ideas(text: str) -> list[int]:
    try:
        return [int(each) for each in text.split(",") if each.strip()]
    except ValueError as wrong:
        raise CommandError(f"--ideas takes idea numbers from 0, like 0,1,2: {text!r}") from wrong


class Command(BaseCommand):
    help = (
        "Copy a chat waiting at its Ideas card, answer the card and let the Producer plan and "
        "draw with this code until it stops; no clip is filmed."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--session", required=True, help="The saved chat's id.")
        parser.add_argument("--label", required=True, help="The run's name, e.g. old or new.")
        parser.add_argument(
            "--ideas", help="Ideas to tick, by index from 0 (e.g. 0,1,2). Default: its picks."
        )
        parser.add_argument("--times", type=int, default=1, help="How many tries. Default 1.")
        parser.add_argument(
            "--keep-copies", action="store_true", help="Keep the copied chats after the run."
        )
        parser.add_argument("--out", type=Path, required=True, help="Folder the run goes in.")

    def handle(self, *args: Any, **options: Any) -> None:
        require_bench_allowed()
        ideas = _ideas(options["ideas"]) if options["ideas"] is not None else None
        if ideas == []:
            raise CommandError("--ideas names no idea.")
        try:
            folder, run = continue_from_ideas.continue_from_ideas(
                options["session"],
                label=options["label"],
                out=options["out"],
                ideas=ideas,
                times=options["times"],
                keep_copies=options["keep_copies"],
            )
        except continue_from_ideas.Refused as refused:
            raise CommandError(str(refused)) from refused
        self.stdout.write(f"{folder}\n{sheet.summary(run)}")
