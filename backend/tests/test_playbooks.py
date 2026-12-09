import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest

from agents import playbooks


def test_no_advice_sentence_is_shared_between_playbooks() -> None:
    books_by_sentence: dict[str, set[playbooks.Playbook]] = defaultdict(set)
    for name in playbooks.names():
        entries = re.split(r"\n[^\S\n]*\n|\n(?=\||#|[^\S\n]*(?:- |\d+\. ))", playbooks.read(name))
        for entry in entries:
            line = " ".join(entry.split())
            if line.startswith(("#", "This playbook gives advice.")):
                continue
            line = re.sub(r"^(?:- |\s*\d+\. )", "", line)
            cells = line.split("|") if line.startswith("|") else [line]
            for cell in cells:
                for sentence in re.split(r'(?<=[.!?]["”])\s+|(?<=[.!?])\s+', cell.strip()):
                    sentence = sentence.strip(' .!?"“”')
                    if len(sentence.split()) >= 5:
                        books_by_sentence[sentence].add(name)

    repeated = {
        sentence: sorted(names) for sentence, names in books_by_sentence.items() if len(names) > 1
    }

    assert not repeated


@pytest.mark.parametrize("name", ["planning", "edit"])
def test_shared_advice_uses_the_tools_for_each_path(name: playbooks.Playbook) -> None:
    direct = playbooks.read(name)

    assert "scene agent" not in direct and "start_scene_agent" not in direct
    assert "<!-- Old path:" not in direct


def test_the_playbooks_load_in_the_backend_image(tmp_path: Path) -> None:
    result = load_in_backend_image(tmp_path)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("missing_file", "malformed_content", "error"),
    [
        ("sound.md", None, "sound.md"),
        (None, "  \n", "Empty playbook"),
    ],
)
def test_invalid_playbook_stops_startup_in_the_backend_image(
    tmp_path: Path, missing_file: str | None, malformed_content: str | None, error: str
) -> None:
    result = load_in_backend_image(tmp_path, content=malformed_content, missing_file=missing_file)

    assert result.returncode != 0
    assert error in result.stderr


def load_in_backend_image(
    tmp_path: Path, *, content: str | None = None, missing_file: str | None = None
) -> subprocess.CompletedProcess[str]:
    backend = Path(__file__).resolve().parents[1]
    image = tmp_path / "app"
    (image / "agents").mkdir(parents=True)
    (image / "agents/__init__.py").touch()
    shutil.copy(backend / "agents/playbooks.py", image / "agents/playbooks.py")
    image_docs = image / "docs/playbooks"
    shutil.copytree(
        backend.parent / "docs/playbooks",
        image_docs,
        ignore=shutil.ignore_patterns(missing_file) if missing_file else None,
    )
    if content:
        (image_docs / "checking.md").write_text(content, encoding="utf-8")

    return subprocess.run(
        [sys.executable, "-c", "from agents import playbooks; playbooks.load()"],
        cwd=image,
        capture_output=True,
        text=True,
        check=False,
    )
