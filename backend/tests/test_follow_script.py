"""Run deploy/follow.sh against a real git origin and a fake deploy.sh: it deploys the
followed branch each time the branch moves, waits out a busy app, and leaves a failed commit
alone until the next push."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Logs the branch and FORCE it was called with, checks the branch out as deploy.sh does, and
# exits with $FAKE_EXIT (75 is deploy.sh's "still in use").
FAKE_DEPLOY = r"""#!/usr/bin/env bash
echo "$1 FORCE=${FORCE:-0}" >> "$CALLS"
cd "$(dirname "$0")/.."
git fetch -q origin "$1" && git checkout -q --detach FETCH_HEAD
[[ -z "${DOOR_RESTARTS:-}" ]] || echo "$DOOR_RESTARTS" > "$CALLS.door"
[[ "${FAKE_EXIT:-0}" == 75 ]] && echo "Still in use after 30 minutes: 1 person used the app." >&2
exit "${FAKE_EXIT:-0}"
"""

# The app's answer to follow.sh's check after a restart: $FAKE_HEALTH, as curl's -w code.
FAKE_CURL = r"""#!/usr/bin/env bash
echo "curl $*" >> "$CALLS.curl"
printf '%s' "${FAKE_HEALTH:-401}"
"""

# The services running after the restart ($FAKE_RUNNING) and the worker's restart count.
FAKE_DOCKER = r"""#!/usr/bin/env bash
args=" $* "
if [[ "$args" == *" ps --status running --services "* ]]; then
  printf '%s\n' ${FAKE_RUNNING:-backend worker beat mail web db redis}
elif [[ "$args" == *" ps -q "* ]]; then
  printf 'c1\nc2\n'
elif [[ "$1" == inspect && "$args" == *"{{.Id}}"* ]]; then
  # The door, which lives on through deploys: its restart count so far.
  echo "door1 $(cat "$CALLS.door" 2>/dev/null || echo 0)"
elif [[ "$1" == inspect ]]; then
  printf '/adforge-backend-1 0\n/adforge-worker-1 %s\n' "${FAKE_RESTARTS:-0}"
fi
"""


class Box:
    """An origin with branches, a checkout of it with the fake deploy.sh, and follow.sh's
    files."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.origin = tmp_path / "origin.git"
        self.work = tmp_path / "work"
        self.repo = tmp_path / "repo"
        self.calls = tmp_path / "calls.txt"
        self.branch_file = tmp_path / "branch"
        self.state = tmp_path / "state"
        self.log = tmp_path / "follow.log"
        self.calls.touch()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name, body in {"curl": FAKE_CURL, "docker": FAKE_DOCKER}.items():
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        subprocess.run(["git", "init", "-q", "--bare", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.work)], check=True)
        (self.work / "deploy").mkdir()
        (self.work / "deploy/deploy.sh").write_text(FAKE_DEPLOY)
        (self.work / "deploy/deploy.sh").chmod(0o755)
        self.push("main", "start")
        subprocess.run(
            ["git", "clone", "-q", "-b", "main", str(self.origin), str(self.repo)], check=True
        )
        self.follow("main")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(self.work), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def push(self, branch: str, message: str) -> str:
        """A new commit on `branch` in the origin; its sha."""
        self.git("checkout", "-q", "-B", branch)
        (self.work / "change.txt").write_text(message)
        self.git("add", ".")
        self.git("commit", "-qm", message)
        self.git("push", "-q", "origin", branch)
        return self.git("rev-parse", "HEAD")

    def follow(self, branch: str) -> None:
        self.branch_file.write_text(f"{branch}\n")

    def check(self, *args: str, **env: str) -> list[str]:
        """Run follow.sh once; the deploy.sh calls it made."""
        before = len(self.calls.read_text().splitlines())
        result = subprocess.run(
            ["bash", str(ROOT / "deploy/follow.sh"), *args],
            env={
                **os.environ,
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "FOLLOW_HEALTH_SECONDS": "0",
                "FOLLOW_SETTLE_SECONDS": "0",
                "CALLS": str(self.calls),
                "FOLLOW_REPO": str(self.repo),
                "FOLLOW_BRANCH_FILE": str(self.branch_file),
                "FOLLOW_STATE": str(self.state),
                "FOLLOW_LOG": str(self.log),
                **env,
            },
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        return self.calls.read_text().splitlines()[before:]

    def deployed(self) -> str:
        return (self.state / "deployed").read_text().strip()


def test_it_deploys_the_followed_branch_each_time_it_moves(tmp_path: Path) -> None:
    box = Box(tmp_path)
    first = box.git("rev-parse", "main")

    assert box.check() == ["main FORCE=0"]
    assert box.deployed() == first
    assert box.check() == []

    second = box.push("main", "a fix")
    assert box.check() == ["main FORCE=0"]
    assert box.deployed() == second
    assert f"live: main {second[:7]}" in box.log.read_text()


def test_after_the_restart_it_checks_the_app_answers(tmp_path: Path) -> None:
    box = Box(tmp_path)

    box.check()

    assert "app answers" in box.log.read_text()
    assert "127.0.0.1:8000/api/" in (tmp_path / "calls.txt.curl").read_text()


def test_an_app_that_does_not_answer_after_the_restart_is_logged(tmp_path: Path) -> None:
    box = Box(tmp_path)

    box.check(FAKE_HEALTH="000")

    assert "NOT HEALTHY: the API doesn't answer" in box.log.read_text()
    # It runs, so the next check doesn't deploy it again.
    assert box.deployed() == box.git("rev-parse", "main")
    assert box.check() == []


def test_a_missing_page_is_not_an_answer(tmp_path: Path) -> None:
    box = Box(tmp_path)

    box.check(FAKE_HEALTH="404")

    assert "NOT HEALTHY: the API doesn't answer" in box.log.read_text()


def test_a_stopped_or_restarting_worker_is_not_healthy(tmp_path: Path) -> None:
    box = Box(tmp_path)
    box.check(FAKE_RUNNING="backend beat mail web db redis")
    assert "NOT HEALTHY: worker isn't running" in box.log.read_text()

    box.push("main", "next")
    box.check(FAKE_RESTARTS="3")
    assert "NOT HEALTHY: restarted since the deploy: /adforge-worker-1" in box.log.read_text()


def test_switching_the_branch_deploys_the_new_one(tmp_path: Path) -> None:
    box = Box(tmp_path)
    box.check()
    proto = box.push("prototype/idea", "an idea")

    box.follow("prototype/idea")

    assert box.check() == ["prototype/idea FORCE=0"]
    assert box.deployed() == proto


def test_a_busy_app_is_tried_again_on_the_next_check(tmp_path: Path) -> None:
    box = Box(tmp_path)

    assert box.check(FAKE_EXIT="75") == ["main FORCE=0"]
    assert not (box.state / "deployed").exists()
    assert "1 person used the app. The next check tries again." in box.log.read_text()

    assert box.check() == ["main FORCE=0"]
    assert box.deployed() == box.git("rev-parse", "main")


def test_a_failed_deploy_waits_for_the_next_push(tmp_path: Path) -> None:
    box = Box(tmp_path)

    assert box.check(FAKE_EXIT="1") == ["main FORCE=0"]
    assert "FAILED main" in box.log.read_text()
    assert box.check() == []

    box.push("main", "the fix for the fix")
    assert box.check() == ["main FORCE=0"]


def test_now_deploys_without_waiting_even_a_commit_that_failed(tmp_path: Path) -> None:
    box = Box(tmp_path)
    box.check(FAKE_EXIT="1")

    assert box.check("now") == ["main FORCE=1"]
    assert box.deployed() == box.git("rev-parse", "main")


def test_an_empty_branch_file_or_a_missing_branch_deploys_nothing(tmp_path: Path) -> None:
    box = Box(tmp_path)

    box.follow("")
    assert box.check() == []

    box.follow("no-such-branch")
    assert box.check() == []
    assert box.check() == []
    assert box.log.read_text().count("no-such-branch not found") == 1


def test_the_timer_checks_every_20_seconds_to_the_second() -> None:
    timer = (ROOT / "deploy/adforge-follow.timer").read_text()

    assert "OnUnitInactiveSec=20s" in timer
    # systemd's default lets a timer fire up to a minute late.
    assert "AccuracySec=1s" in timer


def test_the_image_copies_every_file_the_beat_tracking_warm_up_imports() -> None:
    """The cloud image compiles beat tracking before it copies the rest of the code, from
    only the files it names (deploy/backend.Dockerfile). A new import of our own code there
    would break the build."""
    dockerfile = (ROOT / "deploy/backend.Dockerfile").read_text()
    [early] = [
        line
        for line in dockerfile.splitlines()
        if line.startswith("COPY") and "jobs/beat_tracking.py" in line
    ]
    copied = {Path(part).stem for part in early.split()[1:-1]}
    jobs = ROOT / "backend/jobs"
    imported = {"__init__", "beat_tracking"}
    for name in ["beat_tracking", "music_audio"]:
        for line in (jobs / f"{name}.py").read_text().splitlines():
            if line.startswith("from ."):
                imported.add(line.split()[1].lstrip("."))
            assert not line.startswith(("from jobs", "import jobs", "from adforge")), line

    assert imported <= copied


def test_a_door_that_crashed_before_this_deploy_is_not_blamed_on_it(tmp_path: Path) -> None:
    """The door lives on through deploys, and Docker's count of its restarts with it."""
    box = Box(tmp_path)
    Path(f"{box.calls}.door").write_text("1")

    box.check()
    assert "NOT HEALTHY" not in box.log.read_text()

    box.push("main", "second")
    box.check(DOOR_RESTARTS="2")
    assert "NOT HEALTHY: restarted since the deploy: /adforge-web-1" in box.log.read_text()
