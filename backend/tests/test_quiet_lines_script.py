"""Run deploy/quiet-lines.sh on a small repo: the lines two commits don't share."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HEADER = "# Why each line is here\n\n"


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        (path / "deploy").mkdir(parents=True)
        shutil.copy(ROOT / "deploy/quiet-lines.sh", path / "deploy/quiet-lines.sh")
        self.git("init", "-q")

    def git(self, *args: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@t"]
        return subprocess.run(
            ["git", *who, "-C", str(self.path), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, listed: str | None = None) -> str:
        if listed is not None:
            (self.path / "deploy/quiet-deploys.txt").write_text(listed)
        self.git("add", ".")
        self.git("commit", "-qm", "next", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def lines(self, *commits: str) -> tuple[int, str, str]:
        ran = subprocess.run(
            ["bash", str(self.path / "deploy/quiet-lines.sh"), *commits],
            capture_output=True,
            text=True,
        )
        return ran.returncode, ran.stdout, ran.stderr


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "repo")


def test_it_prints_only_the_lines_the_range_adds(repo: Repo) -> None:
    before = repo.commit(HEADER + "Old one: long live\n")
    repo.commit(HEADER + "Old one: long live\n++ Task renamed: the old code queues it\n")
    after = repo.commit(
        HEADER + "Old one: long live\n++ Task renamed: the old code queues it\n# a note\n\nThird\n"
    )

    assert repo.lines(before, after) == (
        0,
        "++ Task renamed: the old code queues it\nThird\n",
        "",
    )


def test_going_back_or_to_another_branch_prints_the_lines_it_takes_away(repo: Repo) -> None:
    before = repo.commit(HEADER + "Old one: long live\n")
    after = repo.commit(HEADER + "Old one: long live\nTask renamed\n")
    repo.git("checkout", "-q", before)
    sibling = repo.commit()

    assert repo.lines(after, before) == (0, "Task renamed\n", "")
    assert repo.lines(after, sibling) == (0, "Task renamed\n", "")


def test_a_line_may_start_with_an_issue_number(repo: Repo) -> None:
    before = repo.commit(HEADER)
    after = repo.commit(HEADER + "#12 Task renamed\n#\n#\ta note\n")

    assert repo.lines(before, after) == (0, "#12 Task renamed\n", "")


def test_a_range_that_adds_none_prints_nothing(repo: Repo) -> None:
    before = repo.commit(HEADER + "Old one: long live\n")

    assert repo.lines(before, repo.commit()) == (0, "", "")


def test_the_file_itself_arriving_counts_its_lines_only(repo: Repo) -> None:
    before = repo.commit()
    header_only = repo.commit(HEADER)

    assert repo.lines(before, header_only) == (0, "", "")
    assert repo.lines(before, repo.commit(HEADER + "First\n")) == (0, "First\n", "")


def test_a_commit_it_doesnt_have_is_not_read_as_none(repo: Repo) -> None:
    status, printed, said = repo.lines("0" * 40, repo.commit(HEADER))

    assert (status, printed) == (2, "")
    assert "isn't in this copy of the code" in said
    assert repo.lines("HEAD")[0] == 2
