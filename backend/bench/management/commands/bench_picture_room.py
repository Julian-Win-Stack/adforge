"""Replay the picture room over saved chats, writing nothing (spec #1745). See
bench/picture_room_replay.py. It only reads, so it also runs where shop owners are served."""

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from bench.picture_room_replay import replay
from chat.models import Session


class Command(BaseCommand):
    help = "Replay the picture room over chats: steps, biggest request, pictures shown again."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("sessions", nargs="+", help="The chats' session ids.")

    def handle(self, *args: Any, **options: Any) -> None:
        for session_id in options["sessions"]:
            session = Session.objects.get(pk=session_id)
            self.stdout.write(f"{session_id}  {session.name}")
            for line in replay(session).lines():
                self.stdout.write(f"  {line}")
