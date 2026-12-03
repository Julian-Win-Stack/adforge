"""Advice given only to the agent doing the work it describes."""

import re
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
    "choosing-the-person",
    "setting-the-scene",
    "sound",
]

_HERE = Path(__file__).resolve()
_REPO_DOCS = _HERE.parents[2] / "docs/playbooks"
_IMAGE_DOCS = _HERE.parents[1] / "docs/playbooks"
_PATH_VERSIONS = re.compile(r"^(.+)\n *<!-- Old path: (.+) -->$", re.MULTILINE)


@cache
def read(name: Playbook, *, one_agent: bool = False) -> str:
    """Read the direct Markdown or restore the adjacent old-path wording for legacy chats."""
    directory = _REPO_DOCS if _REPO_DOCS.is_dir() else _IMAGE_DOCS
    path = directory / f"{name}.md"
    words = path.read_text(encoding="utf-8").strip()
    if not words:
        raise ValueError(f"Empty playbook: {path}")
    return _PATH_VERSIONS.sub(r"\1" if one_agent else r"\2", words)


@cache
def reminders(name: Playbook) -> tuple[str, ...]:
    sections = read(name).split("\n\n", 3)
    if len(sections) == 4 and sections[2] == "## Five reminders":
        lines = []
        for line in sections[3].splitlines():
            if line.startswith("#"):
                break
            if line.strip():
                lines.append(line)
        if len(lines) == 5 and all(line.startswith("- ") and line[2:].strip() for line in lines):
            return tuple(line[2:].strip() for line in lines)
    raise ValueError(f"Playbook {name} needs five one-line reminders after its opening advice")


def load() -> None:
    """Check that every playbook and its reminders are available at startup."""
    for name in names():
        reminders(name)


def names() -> tuple[Playbook, ...]:
    return get_args(Playbook)
