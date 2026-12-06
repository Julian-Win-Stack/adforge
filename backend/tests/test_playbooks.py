import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import get_args

import pytest

from agents import playbooks


@pytest.mark.parametrize("name", get_args(playbooks.Playbook))
def test_each_playbook_has_one_to_five_reminders(name: playbooks.Playbook) -> None:
    reminders = playbooks.reminders(name)
    assert 1 <= len(reminders) <= 5
    assert all(reminder and "\n" not in reminder for reminder in reminders)


@pytest.mark.parametrize("name", get_args(playbooks.Playbook))
def test_each_playbook_header_distinguishes_advice_from_checks(name: playbooks.Playbook) -> None:
    advice = playbooks.read(name)

    assert advice.split("\n\n")[1] == "This playbook gives advice. A line that code checks says so."
    assert "Code enforces none of it" not in advice
    assert "The shop owner's ask wins" not in advice


def test_no_advice_sentence_is_shared_between_playbooks() -> None:
    books_by_sentence: dict[str, set[playbooks.Playbook]] = defaultdict(set)
    for name in playbooks.names():
        for line in playbooks.read(name).splitlines():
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
    assert all(reminder in direct for reminder in playbooks.reminders(name))


@pytest.mark.parametrize("count", [1, 5])
def test_playbook_with_one_to_five_reminders_loads_in_the_backend_image(
    tmp_path: Path, count: int
) -> None:
    items = "\n".join(f"- Read this reminder {number}." for number in range(1, count + 1))
    result = load_in_backend_image(
        tmp_path, content=f"# Checking\n\nOpening advice.\n\n## Reminders\n\n{items}\n"
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("missing_file", "malformed_content", "error"),
    [
        ("sound.md", None, "sound.md"),
        (
            None,
            "# A playbook without reminders\n",
            "Playbook checking needs one to five one-line reminders after its opening advice",
        ),
        (
            None,
            "# Checking\n\nOpening advice.\n\n## Reminders\n\n## Checking pictures\n",
            "Playbook checking needs one to five one-line reminders after its opening advice",
        ),
        (
            None,
            "# Checking\n\nOpening advice.\n\n## Reminders\n\n"
            "- One\n- Two\n- Three\n- Four\n- Five\n\n- Six\n\n## Checking pictures\n",
            "Playbook checking needs one to five one-line reminders after its opening advice",
        ),
        (
            None,
            "# Checking\n\nOpening advice.\n\n## Reminders\n\n- One\nContinues here.\n",
            "Playbook checking needs one to five one-line reminders after its opening advice",
        ),
        (
            None,
            "# Checking\n\nOpening advice.\n\n## Reminders\n\n- One\n- \n\n## Checking pictures\n",
            "Playbook checking needs one to five one-line reminders after its opening advice",
        ),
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
