"""Redo one scene's starting picture, end picture or clip step, or an ad's join, with the
checked-out code on copies of a saved chat, several times at once (spec #1590). See
bench/redo.py."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from bench import redo, sheet
from bench.resend import Refused
from bench.safety import require_bench_allowed


class Command(BaseCommand):
    help = (
        "Redo a scene's picture or clip step, or an ad's join, with this code on copies of a "
        "saved chat."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--session", required=True, help="The saved chat's session id.")
        parser.add_argument("--ad", type=int, required=True, help="The ad's number.")
        parser.add_argument("--scene", type=int, help="The scene's number; a join needs none.")
        parser.add_argument(
            "--item", type=int, help="Prototype: redo this older picture of the scene instead."
        )
        parser.add_argument("--what", required=True, choices=redo.WHATS, help="The step to redo.")
        parser.add_argument("--label", required=True, help="The run's name, e.g. main or new.")
        parser.add_argument(
            "--times",
            type=int,
            help="How many tries. Default 5 for a picture, 2 for a clip; a join runs once.",
        )
        parser.add_argument(
            "--keep-copies",
            action="store_true",
            help="Keep each try's copy of the chat, to open in the app, instead of deleting it.",
        )
        parser.add_argument("--out", type=Path, required=True, help="Folder the run goes in.")

    def handle(self, *args: Any, **options: Any) -> None:
        require_bench_allowed()
        try:
            folder, run, kept = redo.redo(
                options["session"],
                ad=options["ad"],
                scene=options["scene"],
                item=options["item"],
                what=options["what"],
                label=options["label"],
                times=options["times"],
                out=options["out"],
                keep_copies=options["keep_copies"],
            )
        except Refused as refused:
            raise CommandError(str(refused)) from refused
        lines = [str(folder), sheet.summary(run)]
        lines += [f"Copy kept: {copy}" for copy in kept]
        self.stdout.write("\n".join(lines))
