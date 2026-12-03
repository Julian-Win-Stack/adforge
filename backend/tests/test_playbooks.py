import shutil
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest

from agents import playbooks


@pytest.mark.parametrize("name", get_args(playbooks.Playbook))
def test_each_playbook_has_five_reminders(name: playbooks.Playbook) -> None:
    reminders = playbooks.reminders(name)
    assert len(reminders) == 5
    assert all(reminder and "\n" not in reminder for reminder in reminders)


@pytest.mark.parametrize("name", ["planning", "edit"])
def test_shared_advice_uses_the_tools_for_each_path(name: playbooks.Playbook) -> None:
    direct = playbooks.read(name, one_agent=True)
    legacy = playbooks.read(name)

    assert "scene agent" not in direct and "start_scene_agent" not in direct
    assert "scene agent" in legacy
    assert "<!-- Old path:" not in direct + legacy
    assert all(reminder in direct and reminder in legacy for reminder in playbooks.reminders(name))


@pytest.mark.parametrize(
    ("missing_file", "malformed_content", "error"),
    [
        ("sound.md", None, "sound.md"),
        (
            None,
            "# A playbook without reminders\n",
            "Playbook checking needs five one-line reminders",
        ),
        (
            None,
            "# Checking\n\nOpening advice.\n\n## Five reminders\n\n"
            "- One\n- Two\n- Three\n- Four\n- Five\n\n- Six\n\n## Checking pictures\n",
            "Playbook checking needs five one-line reminders",
        ),
    ],
)
def test_invalid_playbook_stops_startup_in_the_backend_image(
    tmp_path: Path, missing_file: str | None, malformed_content: str | None, error: str
) -> None:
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
    if malformed_content:
        (image_docs / "checking.md").write_text(malformed_content, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-c", "from agents import playbooks; playbooks.load()"],
        cwd=image,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert error in result.stderr
