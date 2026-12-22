"""Advice given only to the agent doing the work it describes."""

from functools import cache
from pathlib import Path
from typing import Literal, get_args

Playbook = Literal[
    "product-shot",
    "people",
    "talking-scene",
    "checking",
    "planning",
    "edit",
    "starting-guide",
    "ad-types",
    "story",
    "choosing-the-person",
    "setting-the-scene",
    "sound",
]

_HERE = Path(__file__).resolve()
_REPO_DOCS = _HERE.parents[2] / "docs/playbooks"
_IMAGE_DOCS = _HERE.parents[1] / "docs/playbooks"


@cache
def read(name: Playbook) -> str:
    """Read the advice the Producer's tools hand over."""
    directory = _REPO_DOCS if _REPO_DOCS.is_dir() else _IMAGE_DOCS
    path = directory / f"{name}.md"
    words = path.read_text(encoding="utf-8").strip()
    if not words:
        raise ValueError(f"Empty playbook: {path}")
    return words


def load() -> None:
    """Check that every playbook is available at startup."""
    for name in names():
        read(name)


def names() -> tuple[Playbook, ...]:
    return get_args(Playbook)
