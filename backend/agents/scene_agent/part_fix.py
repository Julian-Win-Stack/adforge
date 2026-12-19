"""STUB for Builder B's wiring (fix 8 prototype): replaced by Builder A's engine on merge."""

from dataclasses import dataclass, field
from typing import Any

from jobs.models import Job


@dataclass(frozen=True)
class PartFix:
    key: str
    way: str
    photo: str
    reason: str
    record: dict[str, Any] = field(default_factory=dict)


def fix_part(
    job: Job,
    key: str,
    *,
    part: str,
    what: str,
    colour: str = "",
    owner_photo: str = "",
    scene: int | None = None,
) -> PartFix:
    raise NotImplementedError("fix_part is Builder A's engine")
