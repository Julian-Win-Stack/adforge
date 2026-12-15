"""Replay the picture room (spec #1745, `agents/picture_room.py`) over a saved chat, turn by
turn, writing nothing. Each Producer turn's request is rebuilt from the chat as it stands, the
pictures that would leave leave, and the request's picture bytes are weighed as Bedrock is
sent them. Summaries are not replayed, so a request is at least as big as the real one."""

from dataclasses import dataclass, field
from typing import Any

from agents import loop, picture_room
from agents.producer import PRODUCER
from chat import messages
from chat.models import Session
from gateway import anthropic_adapter
from gateway.types import Happened, Shown

_MB = 1_000_000


@dataclass
class Replay:
    turns: int = 0
    steps: list[str] = field(default_factory=list)
    biggest_mb: float = 0.0
    biggest_without_mb: float = 0.0
    # A picture that left and was shown again in a later answer.
    shown_again: list[str] = field(default_factory=list)
    # A turn whose request did not start word for word as the one before, with no step.
    changed_starts: int = 0
    unreadable: int = 0

    def lines(self) -> list[str]:
        return [
            f"{self.turns} turns, {len(self.steps)} steps; biggest request {self.biggest_mb:.1f} "
            f"MB of pictures (without leaving: {self.biggest_without_mb:.1f} MB); "
            f"{len(self.shown_again)} left pictures shown again; "
            f"{self.changed_starts} turns whose start changed without a step; "
            f"{self.unreadable} pictures unreadable (weighed 0).",
            *(f"  step: {step}" for step in self.steps),
            *(f"  shown again: {label}" for label in self.shown_again),
        ]


def replay(session: Session) -> Replay:
    history, *_ = loop._conversation(PRODUCER, session)
    history = loop.without_refused_pictures(session, PRODUCER.purpose, history)
    starts: list[int] = []
    anthropic_adapter._messages(
        history,
        {picture.key: {} for item in history for picture in item.pictures},
        assistant_starts=starts,
    )
    owner_photos = {photo.file for photo in messages.owner_photos(session).values()}
    scene_of = picture_room.scenes_of_steps(session)
    report = Replay()
    sizes: dict[str, int] = {}

    def weigh(picture: Shown) -> int:
        if picture.key not in sizes:
            try:
                sizes[picture.key] = picture_room.weigh(picture)
            except Exception:
                report.unreadable += 1
                sizes[picture.key] = 0
        return sizes[picture.key]

    left: dict[str, dict[str, str]] = {}
    left_keys: set[str] = set()
    seen: set[str] = set()
    sent: list[Any] = []
    # Each turn is asked with everything before its reply; the last with the whole chat.
    for end in [*starts[1:], len(history)]:
        request: list[Happened] = history[:end]
        rendered = loop.first_pictures(picture_room.apply_left(request, left))
        report.biggest_without_mb = max(
            report.biggest_without_mb, _weight(loop.first_pictures(request), weigh) / _MB
        )
        kinds = picture_room.Kinds.of(
            request, rendered, seen=seen, owner_photos=owner_photos, scene_of=scene_of
        )
        step = picture_room.choose_step(rendered, kinds, weigh=weigh) if report.turns else None
        if step is not None:
            for item, picture in picture_room.places_left(request, rendered, step.keys):
                left.setdefault(str(item.source_id), {})[picture.key] = ""
            left_keys.update(step.keys)
            rendered = loop.first_pictures(picture_room.apply_left(request, left))
            report.steps.append(
                f"turn {report.turns + 1}: {len(step.keys)} pictures left, "
                f"{step.before / _MB:.1f} MB -> {step.after / _MB:.1f} MB"
            )
        elif rendered[: len(sent)] != sent:
            report.changed_starts += 1
        keys = {picture.key for item in rendered for picture in item.pictures}
        report.shown_again.extend(
            picture.label
            for item in rendered
            for picture in item.pictures
            if picture.key in left_keys and picture.key not in seen
        )
        report.biggest_mb = max(report.biggest_mb, _weight(rendered, weigh) / _MB)
        seen = keys
        sent = rendered
        report.turns += 1
    return report


def _weight(request: list[Happened], weigh: Any) -> int:
    pictures = {picture.key: picture for item in request for picture in item.pictures}
    return sum(weigh(picture) for picture in pictures.values())
