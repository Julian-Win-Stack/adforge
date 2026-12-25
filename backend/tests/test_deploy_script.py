"""Run deploy/deploy.sh with a fake docker: it builds, waits, saves, checks again, then
restarts, or switches side by side when the machine says so."""

import fcntl
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from adforge.celery import TAKE_NO_TASKS_YET

ROOT = Path(__file__).resolve().parents[2]

# Logs every call. `ps --status running` names the running services; the busy check reads the
# next count from busy-counts (one per line, 0 once they run out); pg_dump fails when told to.
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
args=" $* "
# The backend's and the worker's containers (copies_of in deploy.sh), one a line: id, running,
# restart policy, name.
copies=$(dirname "$CALLS")/copies
workers=$(dirname "$CALLS")/workers
touch "$copies" "$workers"
if [[ "$args" == " ps -aq "*"service=worker "* ]]; then
  cut -d' ' -f1 "$workers"; exit 0
elif [[ "$args" == " ps -aq "* ]]; then
  cut -d' ' -f1 "$copies"; exit 0
elif [[ "$args" == " inspect -f {{.Id}} "* ]]; then
  for id in "${@:4}"; do grep -h "^$id " "$copies" "$workers"; done; exit 0
elif [[ "$args" == *" inspect -f {{range .Config.Env}}"*" old-worker " ]]; then
  echo "GIT_COMMIT=${WORKER_COMMIT:-${RUNNING_COMMIT:-}}"; exit 0
elif [[ "$args" == *" inspect -f {{range .Config.Env}}"* ]]; then
  echo "GIT_COMMIT=${RUNNING_COMMIT:-}"; exit 0
elif [[ "$args" == *" inspect -f {{index .Config.Labels "* ]]; then
  echo "hash-1 sha256:1 caddy:1"; exit 0
elif [[ "$args" == " image inspect "* ]]; then
  echo "${CADDY_IMAGE:-sha256:1}"; exit 0
elif [[ "$args" == *" inspect -f {{.Name}} "* ]]; then
  echo "/adforge-backend-1"; exit 0
elif [[ "$args" == " update --restart=no "* ]]; then
  sed -i "s/^$3 true unless-stopped/$3 true no/" "$copies" "$workers"
  # The deploy is cut off right here, once.
  [[ "$3" == "${CUT_OFF_AT:-}" && $(grep -c "restart=no $3" "$CALLS") == 1 ]] && kill -TERM "$PPID"
  exit 0
elif [[ "$args" == " rm "* ]]; then
  sed -i "/^${@: -1} /d" "$copies" "$workers"; exit 0
elif [[ "$args" == *" cancel_consumer celery " ]]; then
  [[ "${WORKER_DEAF:-0}" == 1 ]] && { echo "Error: No nodes replied"; exit 69; }
  echo "->  celery@old-worker: OK"; exit 0
elif [[ "$args" == " exec new-worker "*" take_tasks_again " ]]; then
  [[ "${NEW_WORKER_DEAF:-0}" == 1 ]] && { echo "Error: No nodes replied"; exit 69; }
  # The deploy is cut off right here: this runs in a $( ) of it, so not its parent but the script.
  [[ "${CUT_OFF_AT:-}" == taking ]] && pkill -TERM -o -f "$(dirname "$CALLS")/repo/deploy/deploy.sh"
  echo "->  celery@new-worker: OK"; exit 0
elif [[ "$args" == " exec new-worker celery "*" active_queues " ]]; then
  # The queues it reads: none until it is told to, the NEW_WORKER_HEARS-th time.
  echo "->  celery@new-worker: OK"
  if [[ "${NEW_WORKER_DEAF:-0}" == 0 ]] \
    && (($(grep -c "exec new-worker .* take_tasks_again" "$CALLS") >= ${NEW_WORKER_HEARS:-1}))
  then echo "    * {'name': 'celery', 'exchange': {}}"; else echo "    - empty -"; fi
  exit 0
elif [[ "$args" == *" take_tasks_again " ]]; then
  # Doesn't hear the first UNDO_FAILS times.
  (($(grep -c "exec old-worker .* take_tasks_again" "$CALLS") <= ${UNDO_FAILS:-0})) && exit 69
  echo "->  celery@old-worker: OK"; exit 0
elif [[ "$args" == " exec old-worker celery "*" ping " ]]; then
  exit "${WORKER_JAMMED:-0}"
elif [[ "$args" == " logs new-worker " ]]; then
  echo "${NEW_WORKER_LOG:-}"; exit 0
elif [[ "$args" == " exec new-worker celery "*" ping " ]]; then
  # Answers from the NEW_WORKER_ANSWERS-th time on.
  (($(grep -c "exec new-worker .* ping$" "$CALLS") >= ${NEW_WORKER_ANSWERS:-1})); exit
elif [[ "$args" == *" --scale worker=2 "* ]]; then
  echo "new-worker false unless-stopped /adforge-worker-2" >> "$workers"; exit 0
elif [[ "$args" == " cp "* ]]; then
  cp "$2" "$(dirname "$CALLS")/told-to-wait"; exit 0
elif [[ "$args" == " start new-worker " ]]; then
  sed -i "s/^new-worker false/new-worker true/" "$workers"; exit 0
elif [[ "$args" == *" config --hash "* ]]; then
  printf 'backend new\nweb %s\n' "${WEB_HASH:-hash-1}"; exit 0
elif [[ "$args" == *" ps -q web "* ]]; then
  echo "${WEB_ID-web-id}"; exit 0
elif [[ "$args" == *" --scale backend=2 "* ]]; then
  echo "new-id true unless-stopped /adforge-backend-2" >> "$copies"
elif [[ "$args" == *" exec -T web wget "* ]]; then
  # Doesn't answer the first SLOW_START times.
  (($(grep -c "exec -T web wget" "$CALLS") <= ${SLOW_START:-0})) && exit 1
  exit "${NEW_IS_BROKEN:-0}"
elif [[ "$args" == *" up -d --no-deps backend " && "${BACKEND_UP_FAILS:-0}" == 1 ]]; then
  exit 1
elif [[ "$args" == *" up -d --remove-orphans "* && "${LAST_UP_FAILS:-0}" == 1 ]]; then
  exit 1
elif [[ "$args" == *" /etc/caddy/backend _ adforge-backend-2 " ]]; then
  exit "${POINTING_FAILS:-0}"
elif [[ "$args" == *" check_database_changes "* ]]; then
  echo "Pictures are drawn on a-host" >&2
  [[ -z "${UNSAFE:-}" ]] || { echo "$UNSAFE"; exit 1; }
  exit 0
elif [[ "$args" == *" lock_timeout=3s migrate "* ]]; then
  # Refuses the first LOCKED times with what Postgres says, or for good.
  (($(grep -c "lock_timeout" "$CALLS") <= ${LOCKED:-0})) && {
    echo "canceling statement due to lock timeout" >&2; exit 1; }
  [[ "${BAD_CHANGE:-0}" == 1 ]] && { echo "column x already exists" >&2; exit 1; }
  exit 0
fi
[[ "$args" == *" up -d "* ]] && echo "${GIT_COMMIT-unset}|${GIT_BRANCH-unset}" > "$CODE"
if [[ "$args" == *" ps --status running "* ]]; then
  printf 'backend\ndb\nbeat\nmail\nweb\n'
  # The worker isn't there for the first WORKER_OFF looks after an `up`.
  if grep -q " up -d " "$CALLS"; then
    echo look >> "$copies.looks"
    (($(wc -l < "$copies.looks") <= ${WORKER_OFF:-0})) || echo worker
  fi
elif [[ "$args" == *" config --services "* ]]; then
  printf 'backend\n%s\n' "${MIGRATE_SERVICE-migrate}"
elif [[ "$args" == *" ps -q backend "* ]]; then
  echo "app-id"
elif [[ "$args" == *" ps -q worker beat mail "* ]]; then
  printf 'worker-id\nbeat-id\n'
elif [[ "$args" == *" stop ${STOP_FAILS:-none} "* ]]; then
  # Fails once, as when the deploy is cut off there.
  (($(grep -c " stop $STOP_FAILS" "$CALLS") > 1)) || exit 1
elif [[ "$args" == *" exec -T backend "* ]]; then
  [[ "${BROKEN:-0}" == 1 ]] && { echo "Error: service backend is not running" >&2; exit 1; }
  count=$(head -n 1 "$BUSY_COUNTS" 2>/dev/null)
  sed -i 1d "$BUSY_COUNTS" 2>/dev/null
  count=${count:-0}
  # Someone is on the app, for a check that asks about people.
  [[ "${PEOPLE:-0}" == 1 && "$args" == *"touches.lately()"* ]] && count=$((count + 1))
  echo "Imported nothing"
  echo "$count $count producers and 0 steps are working; 0 people used the app"
elif [[ "$args" == *" run --rm --no-deps -T backend "* ]]; then
  [[ "${MIGRATIONS_MISSING:-0}" == 1 ]] && { echo "Migrations for 'chat':"; exit 1; }
  echo "No changes detected"
elif [[ "$args" == *" page beside "* ]]; then
  exit "${PAGE_FAILS:-0}"
elif [[ "$args" == *" page check "* ]]; then
  [[ "${BAD_RULES:-0}" == 1 ]] && { echo "Error: unrecognized directive" >&2; exit 1; }
elif [[ "$args" == *" exec -T web caddy reload "* ]]; then
  # Refuses the first RELOAD_FAILS times.
  (($(grep -c "caddy reload" "$CALLS") <= ${RELOAD_FAILS:-0})) && {
    echo "Error: connection refused" >&2; exit 1; }
elif [[ "$args" == *" exec -T web cat /etc/caddy/gate.caddy "* ]]; then
  printf '%s' "${DOORS_LOCK-new lock}"
elif [[ "$args" == *" exec -T db pg_dump "* ]]; then
  [[ "${DUMP_FAILS:-0}" == 1 ]] && { echo "pg_dump: connection refused" >&2; exit 1; }
  echo "-- a dump"
elif [[ "$args" == " image prune "* || "$args" == " builder prune "* ]]; then
  [[ "${PRUNE_FAILS:-0}" == 1 ]] && { echo "Error: no space left on device" >&2; exit 1; }
  [[ "${OLD_DOCKER:-0}" == 1 && "$args" == *" --max-used-space "* ]] && {
    echo "unknown flag: --max-used-space" >&2; exit 125; }
  echo "Total reclaimed space: 6GB"
fi
exit 0
"""

# A copy told to stop before this deploy is done after one wait.
FAKE_SLEEP = """#!/usr/bin/env bash
echo "sleep $*" >> "$CALLS"
sed -i "/^before-[a-z]* true no/d" "$(dirname "$CALLS")"/{copies,workers} 2>/dev/null
exit 0
"""


def _deploy(
    tmp_path: Path,
    busy: list[int],
    *,
    args: tuple[str, ...] = (),
    setup: Callable[[list[str]], object] | None = None,
    **env: str,
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy(ROOT / "deploy/deploy.sh", repo / "deploy/deploy.sh")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "start"], check=True)
    if setup is not None:
        given = setup(git)
        # A setup may name what to deploy, once it has made it.
        if isinstance(given, tuple):
            args = given

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {"docker": FAKE_DOCKER, "sleep": FAKE_SLEEP}.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "calls.txt"
    calls.touch()
    (tmp_path / "busy-counts").write_text("".join(f"{n}\n" for n in busy))
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)

    lock = None
    if env.pop("HOLD_LOCK", "") == "1":
        lock = os.open(repo / ".git", os.O_RDONLY)
        fcntl.flock(lock, fcntl.LOCK_EX)
    result = subprocess.run(
        ["bash", str(repo / "deploy/deploy.sh"), *args],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(home),
            "CALLS": str(calls),
            "CODE": str(tmp_path / "code.txt"),
            "BUSY_COUNTS": str(tmp_path / "busy-counts"),
            **env,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    if lock is not None:
        os.close(lock)
    steps = [_step(line) for line in calls.read_text().splitlines()]
    return result, [s for s in steps if s], home / "deploy-backups"


def _step(call: str) -> str:
    """The calls that matter for the order, named in words."""
    if call.startswith("sleep"):
        return "sleep"
    for words, name in [
        (" image prune -f", "drop old app copies"),
        (" builder prune -f --max-used-space 10GB", "cap build files"),
        (" builder prune -f --keep-storage 10GB", "cap build files (old docker)"),
        (" build", "build"),
        (" run --rm --no-deps -T backend ", "migrations"),
        (" exec -T backend ", "check"),
        (" exec -T db pg_dump ", "dump"),
        (" up -d --build", "up --build"),
        (" up -d --no-deps --wait db redis", ""),
        (" up -d --no-deps backend", "backend up"),
        (" up -d", "up"),
    ]:
        if words in call:
            return name
    return ""


def test_it_builds_then_waits_for_running_ads_then_saves_the_database_then_restarts(
    tmp_path: Path,
) -> None:
    result, steps, backups = _deploy(tmp_path, busy=[2, 1, 0])

    assert result.returncode == 0, result.stderr
    assert steps == [
        "build",
        "migrations",
        "check",
        "sleep",
        "check",
        "sleep",
        "check",
        "dump",
        "check",
        "sleep",
        "backend up",
        "up",
        "drop old app copies",
        "cap build files",
    ]
    assert "2 producers and 0 steps are working" in result.stdout
    [dump] = backups.glob("before-deploy-*.sql.gz")
    assert dump.stat().st_size > 0


def test_it_gives_up_without_restarting_when_ads_keep_running_past_the_wait(
    tmp_path: Path,
) -> None:
    result, steps, backups = _deploy(tmp_path, busy=[1] * 20, DEPLOY_WAIT_MINUTES="1")

    # Its own code, so deploy/follow.sh can tell "try again" from a failure.
    assert result.returncode == 75
    assert steps == ["build", "migrations", "check", "sleep", "check", "sleep", "check"]
    assert "nothing was restarted" in result.stderr
    # Who or what it waited for.
    assert "1 producers and 0 steps are working; 0 people used the app" in result.stderr
    assert not backups.exists() or not list(backups.iterdir())


def test_someone_back_while_the_database_is_saved_makes_it_wait_again(tmp_path: Path) -> None:
    result, steps, backups = _deploy(tmp_path, busy=[0, 1, 1, 0, 0])

    assert result.returncode == 0, result.stderr
    assert steps[2:-2] == ["check", "dump", "check", "sleep", "check", "sleep"] + [
        "check",
        "dump",
        "check",
        "sleep",
        "backend up",
        "up",
    ]
    # The second save takes the place of the first, so older deploys' saves are kept.
    assert len(list(backups.glob("before-deploy-*.sql.gz"))) == 1


def _five_old_saves(tmp_path: Path) -> list[str]:
    backups = tmp_path / "home/deploy-backups"
    backups.mkdir(parents=True)
    names = [f"before-deploy-2026010{day}-0000.sql.gz" for day in range(1, 6)]
    for at, name in enumerate(names, start=1):
        (backups / name).write_text("old")
        os.utime(backups / name, (at * 1000, at * 1000))
    return names


def test_someone_back_at_every_save_still_ends_the_wait(tmp_path: Path) -> None:
    """The wait's limit counts the whole deploy, not each round."""
    old = _five_old_saves(tmp_path)

    result, steps, backups = _deploy(tmp_path, busy=[0, 1] * 20, DEPLOY_WAIT_MINUTES="1")

    assert result.returncode == 75
    # Its own saves are gone, and they pushed out none of the real deploys'.
    assert sorted(p.name for p in backups.iterdir()) == old
    assert "up" not in steps
    assert steps.count("sleep") == 2


def test_force_skips_the_wait_but_still_saves_the_database(tmp_path: Path) -> None:
    result, steps, _ = _deploy(tmp_path, busy=[3], FORCE="1")

    assert result.returncode == 0, result.stderr
    assert steps == [
        "build",
        "migrations",
        "dump",
        "sleep",
        "backend up",
        "up",
        "drop old app copies",
        "cap build files",
    ]


def test_a_failed_dump_stops_the_deploy_before_the_restart(tmp_path: Path) -> None:
    result, steps, backups = _deploy(tmp_path, busy=[0], DUMP_FAILS="1")

    assert result.returncode != 0
    assert steps == ["build", "migrations", "check", "dump"]
    assert not list(backups.glob("*.sql.gz"))


def test_only_the_last_five_dumps_are_kept(tmp_path: Path) -> None:
    backups = tmp_path / "home/deploy-backups"
    backups.mkdir(parents=True)
    for day in range(1, 8):
        old = backups / f"before-deploy-2026010{day}-0000.sql.gz"
        old.write_text("old")
        os.utime(old, (day * 1000, day * 1000))

    result, _, _ = _deploy(tmp_path, busy=[0])

    assert result.returncode == 0, result.stderr
    kept = sorted(p.name for p in backups.glob("*.sql.gz"))
    assert len(kept) == 5
    assert "before-deploy-20260101-0000.sql.gz" not in kept
    assert "before-deploy-20260103-0000.sql.gz" not in kept


def test_missing_or_clashing_database_changes_stop_it_before_the_wait(tmp_path: Path) -> None:
    """makemigrations --check on the new image: same-numbered migrations from two branches
    took the cloud machine down once."""
    result, steps, _ = _deploy(tmp_path, busy=[0], MIGRATIONS_MISSING="1")

    assert result.returncode not in (0, 75)
    assert steps == ["build", "migrations"]
    assert "nothing was restarted" in result.stderr


def test_a_backend_that_cannot_say_what_runs_is_not_called_busy(tmp_path: Path) -> None:
    """Waiting on a broken backend would hold back the fix for it: its own exit code."""
    result, steps, _ = _deploy(tmp_path, busy=[-1] * 20, DEPLOY_WAIT_MINUTES="1", BROKEN="1")

    assert result.returncode == 76
    assert steps == ["build", "migrations", "check", "sleep", "check", "sleep", "check"]
    assert "couldn't ask the backend" in result.stderr


def test_a_second_deploy_while_one_runs_leaves_at_once(tmp_path: Path) -> None:
    result, steps, _ = _deploy(tmp_path, busy=[0], HOLD_LOCK="1")

    assert result.returncode == 75
    assert steps == []
    assert "another deploy is running" in result.stderr


def test_a_failed_clean_up_still_counts_as_a_deploy(tmp_path: Path) -> None:
    """The new app already runs by then; the next deploy cleans up instead."""
    result, steps, _ = _deploy(tmp_path, busy=[0], PRUNE_FAILS="1")

    assert result.returncode == 0, result.stderr
    assert steps[-3:] == [
        "drop old app copies",
        "cap build files",
        "cap build files (old docker)",
    ]
    assert "Couldn't remove old app copies" in result.stderr
    assert "Couldn't trim the build files" in result.stderr


def test_an_older_docker_caps_the_build_files_with_its_own_flag(tmp_path: Path) -> None:
    result, steps, _ = _deploy(tmp_path, busy=[0], OLD_DOCKER="1")

    assert result.returncode == 0, result.stderr
    assert steps[-3:] == [
        "drop old app copies",
        "cap build files",
        "cap build files (old docker)",
    ]
    assert "Couldn't trim" not in result.stderr


def _code(tmp_path: Path) -> tuple[str, str]:
    """The commit and branch the restarted containers were given (spec #1974)."""
    commit, branch = (tmp_path / "code.txt").read_text().strip().split("|")
    return commit, branch


def _sha(git: list[str], what: str = "HEAD") -> str:
    return subprocess.run([*git, "rev-parse", what], capture_output=True, text=True).stdout.strip()


def test_with_no_argument_the_containers_get_the_commit_and_the_branch_checked_out(
    tmp_path: Path,
) -> None:
    seen: dict[str, str] = {}

    def on_a_branch(git: list[str]) -> None:
        subprocess.run([*git, "checkout", "-qb", "try-real-photo"], check=True)
        seen["sha"] = _sha(git)

    result, _, _ = _deploy(tmp_path, busy=[0], setup=on_a_branch)

    assert result.returncode == 0, result.stderr
    assert _code(tmp_path) == (seen["sha"], "try-real-photo")


def test_a_detached_checkout_names_no_branch(tmp_path: Path) -> None:
    result, _, _ = _deploy(
        tmp_path, busy=[0], setup=lambda git: subprocess.run([*git, "checkout", "-q", "--detach"])
    )

    assert result.returncode == 0, result.stderr
    commit, branch = _code(tmp_path)
    assert len(commit) == 40
    assert branch == ""


def _with_origin(tmp_path: Path, seen: dict[str, str]) -> Callable[[list[str]], None]:
    """An origin whose main has one more commit, and a branch off it with another."""

    def setup(git: list[str]) -> None:
        origin = tmp_path / "origin"
        work = [*git[:-1], str(tmp_path / "work")]
        subprocess.run(["git", "clone", "-q", git[-1], str(tmp_path / "work")], check=True)
        subprocess.run([*work, "checkout", "-qB", "main"], check=True)
        subprocess.run([*work, "commit", "-q", "--allow-empty", "-m", "on main"], check=True)
        seen["main"] = _sha(work)
        subprocess.run([*work, "checkout", "-qb", "try-x"], check=True)
        subprocess.run([*work, "commit", "-q", "--allow-empty", "-m", "on try-x"], check=True)
        seen["try-x"] = _sha(work)
        subprocess.run(["git", "clone", "-q", "--bare", str(tmp_path / "work"), str(origin)])
        subprocess.run([*git, "remote", "add", "origin", str(origin)], check=True)

    return setup


@pytest.mark.parametrize(
    ("given", "branch"),
    [("try-x", "try-x"), ("main-sha", "main"), ("try-x-sha", "")],
    ids=["a branch", "a commit main holds", "a commit off main"],
)
def test_a_given_branch_or_commit_names_its_branch(tmp_path: Path, given: str, branch: str) -> None:
    seen: dict[str, str] = {}
    setup = _with_origin(tmp_path, seen)
    target = {"try-x": "try-x", "main-sha": "main", "try-x-sha": "try-x"}[given]

    def args_after_setup(git: list[str]) -> tuple[str, ...]:
        setup(git)
        return (seen[target] if given.endswith("-sha") else given,)

    result, _, _ = _deploy(tmp_path, busy=[0], setup=args_after_setup)

    assert result.returncode == 0, result.stderr
    assert _code(tmp_path) == (seen[target], branch)


def _with_a_page(git: list[str]) -> None:
    """The commit deployed publishes its page into a folder (deploy/publish-page.sh)."""
    (Path(git[-1]) / "deploy/publish-page.sh").touch()
    (Path(git[-1]) / "deploy/gate.caddy").write_text("new lock")


def _door(tmp_path: Path) -> list[str]:
    """The calls about the door, and the restart they stand around."""
    names = {
        " run --rm --no-deps -T page check": "check the rules",
        " up -d --remove-orphans": "up",
        " restart web": "restart the door",
        " exec -T web caddy reload --config /etc/caddy/Caddyfile": "reload the door",
    }
    calls = (tmp_path / "calls.txt").read_text().splitlines()
    return [name for call in calls for words, name in names.items() if words in call]


def test_the_doors_rules_are_checked_before_the_restart_and_reloaded_after(tmp_path: Path) -> None:
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_with_a_page)

    assert result.returncode == 0, result.stderr
    assert _door(tmp_path) == ["check the rules", "up", "reload the door"]


def test_broken_rules_for_the_door_stop_it_before_the_wait(tmp_path: Path) -> None:
    result, steps, _ = _deploy(tmp_path, busy=[0], setup=_with_a_page, BAD_RULES="1")

    assert result.returncode not in (0, 75)
    assert steps == ["build", "migrations"]
    assert _door(tmp_path) == ["check the rules"]
    assert "deploy/Caddyfile" in result.stderr
    assert "nothing was restarted" in result.stderr


def test_a_door_that_does_not_take_its_rules_fails_the_deploy(tmp_path: Path) -> None:
    result, steps, _ = _deploy(tmp_path, busy=[0], setup=_with_a_page, RELOAD_FAILS="99")

    assert result.returncode not in (0, 75)
    assert "up" in steps
    assert "door" in result.stderr


def test_a_door_that_is_still_starting_gets_asked_again(tmp_path: Path) -> None:
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_with_a_page, RELOAD_FAILS="1")

    assert result.returncode == 0, result.stderr
    assert _door(tmp_path)[-2:] == ["reload the door", "reload the door"]


def test_a_door_that_still_has_the_old_lock_is_restarted(tmp_path: Path) -> None:
    """A lock file replaced by a new one (sed -i, some editors) never reaches a running door."""
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_with_a_page, DOORS_LOCK="old lock")

    assert result.returncode == 0, result.stderr
    assert _door(tmp_path) == ["check the rules", "up", "restart the door", "reload the door"]
    assert "gate.caddy" in result.stdout


@pytest.mark.parametrize(
    ("setup", "built"),
    [(_with_a_page, "build backend page"), (None, "build backend web")],
    ids=["now", "a commit from before the page service"],
)
def test_each_image_is_built_once(
    tmp_path: Path, setup: Callable[[list[str]], None] | None, built: str
) -> None:
    """Five services share the backend's image: built for each at once, it fills the disk."""
    _deploy(tmp_path, busy=[0], setup=setup)

    builds = [c for c in (tmp_path / "calls.txt").read_text().splitlines() if " build" in c]
    assert [c.split("compose.yml ")[1] for c in builds if "compose.yml" in c] == [built]


def test_a_commit_from_before_the_page_folder_still_deploys(tmp_path: Path) -> None:
    """Going back to an older commit runs this script on a compose file with no page service."""
    result, _, _ = _deploy(tmp_path, busy=[0])

    assert result.returncode == 0, result.stderr
    assert _door(tmp_path) == ["up"]


def _side_by_side(
    value: str = "app", copies: str = "", workers: str = ""
) -> Callable[[list[str]], None]:
    """A machine that says so in deploy/.env, with one backend serving and one worker."""

    def setup(git: list[str]) -> None:
        repo = Path(git[-1])
        _with_a_page(git)
        shutil.copy(ROOT / "deploy/quiet-lines.sh", repo / "deploy/quiet-lines.sh")
        (repo / "deploy/quiet-deploys.txt").write_text("# a note\n")
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "running"], check=True)
        subprocess.run([*git, "tag", "running"], check=True)
        (repo / "deploy/.env").write_text(f"KEY=1\nDEPLOY_SIDE_BY_SIDE={value}\n")
        (repo.parent / "copies").write_text(
            copies or "old-id true unless-stopped /adforge-backend-1\n"
        )
        (repo.parent / "workers").write_text(
            workers or "old-worker true unless-stopped /adforge-worker-1\n"
        )

    return setup


def _switch(tmp_path: Path) -> list[str]:
    """What a deploy did to the app, in order."""
    names = [
        (" lock_timeout=3s migrate", "database changes"),
        (" --scale backend=2 backend", "new backend"),
        (" exec -T web wget ", "ask the new backend"),
        (" up -d --no-deps worker beat mail", "worker, beat and mail"),
        (" /etc/caddy/backend _ adforge-backend-2", "door to the new backend"),
        (" update --restart=no old-id", "old never starts again"),
        (" kill --signal TERM old-id", "old told to stop"),
        (" run --rm --no-deps -T page beside", "page"),
        (" /etc/caddy/backend _ adforge-backend-1", "door to the old backend"),
        (" kill --signal TERM before-id", "earlier backend told to stop again"),
        (" stop worker-id beat-id", "old worker, beat and mail stopped"),
        (" stop app-id", "old backend stopped"),
        (" start app-id", "old backend started"),
        (" start worker-id", "old worker started"),
        (" start beat-id", "old beat started"),
        (" /etc/caddy/backend _ 127.0.0.1", "door shut"),
        (" /etc/caddy/backend _ backend", "door open"),
        (" up -d --no-deps --wait db redis", "Postgres and Redis"),
        (" up -d --no-deps backend worker beat mail", "all of the new version"),
        (" up -d --no-deps backend\n", "new backend"),
        (" rm -f new-id", "new backend removed"),
        (" rm -f before-id", "earlier backend removed"),
        (" exec old-worker celery -A adforge control -t 10 -d celery@old-worker cancel", "pause"),
        (" up --no-start --no-deps --no-recreate --scale worker=2 worker", "new worker"),
        (f" new-worker:{TAKE_NO_TASKS_YET}", "new worker's mark to wait"),
        (" start new-worker", "new worker started"),
        (" -d celery@new-worker ping", "ask the new worker"),
        (" -d celery@new-worker take_tasks_again", "new worker told to take tasks"),
        (" -d celery@new-worker active_queues", "see whether the new worker takes tasks"),
        (" update --restart=no old-worker", "old worker never starts again"),
        (" kill --signal TERM old-worker", "old worker told to stop"),
        (" up -d --no-deps beat mail", "beat and mail"),
        (" exec old-worker celery -A adforge control -t 10 -d celery@old-worker take", "resume"),
        (" kill --signal TERM before-worker", "earlier worker told to stop again"),
        (" rm -f new-worker", "new worker removed"),
        (" rm -f before-worker", "earlier worker removed"),
        (" up -d --remove-orphans", "quiet switch"),
    ]
    calls = (tmp_path / "calls.txt").read_text().splitlines()
    return [name for call in calls for words, name in names if words in call + "\n"]


# The backend is away only between its stop and its start.
QUIET = [
    "old worker, beat and mail stopped",
    "door shut",
    "old backend stopped",
    "Postgres and Redis",
    "database changes",
    "new backend",
    "ask the new backend",
    "door open",
    "quiet switch",
]
SIDE_BY_SIDE = [
    "database changes",
    "door to the old backend",
    "new backend",
    "ask the new backend",
    "worker, beat and mail",
    "door to the new backend",
    "old never starts again",
    "old told to stop",
    "page",
]


def test_side_by_side_moves_the_visitors_once_the_new_backend_and_worker_run(
    tmp_path: Path,
) -> None:
    """With someone on the app all along: only the ad being made is waited for."""
    result, steps, _ = _deploy(
        tmp_path, busy=[1, 0, 0], setup=_side_by_side(), PEOPLE="1", RUNNING_COMMIT="running"
    )

    assert result.returncode == 0, result.stderr
    assert _switch(tmp_path) == SIDE_BY_SIDE
    # And asks about ads once more right before the worker restarts.
    assert steps.count("check") == 4
    assert "Side by side" in result.stdout
    assert _door(tmp_path)[-1] == "reload the door"


@pytest.mark.parametrize(
    ("value", "env", "reason"),
    [
        ("", {}, "DEPLOY_SIDE_BY_SIDE in deploy/.env doesn't include app"),
        ("worker", {}, "DEPLOY_SIDE_BY_SIDE in deploy/.env doesn't include app"),
        ("app", {"UNSAFE": "Not safe: x.0002: drops a column"}, "x.0002: drops a column"),
        ("app", {"WEB_HASH": "hash-2"}, "web has another definition"),
        ("app", {"WEB_ID": ""}, "web is new, gone or not running"),
        ("app", {"CADDY_IMAGE": "sha256:2"}, "web has another image"),
        ("app", {"DOORS_LOCK": "old lock"}, "deploy/gate.caddy was replaced"),
        ("app", {"RUNNING_COMMIT": ""}, "can't tell which commit runs now"),
        ("app", {"RUNNING_COMMIT": "gone"}, "can't tell what deploy/quiet-deploys.txt says"),
    ],
)
def test_each_quiet_reason_takes_the_quiet_path_and_is_printed(
    tmp_path: Path, value: str, env: dict[str, Any], reason: str
) -> None:
    result, _, _ = _deploy(
        tmp_path, busy=[0], setup=_side_by_side(value), **{"RUNNING_COMMIT": "running", **env}
    )

    assert result.returncode == 0, result.stderr
    assert _switch(tmp_path) == QUIET
    assert f"  {reason}" in result.stdout or f": {reason}" in result.stdout
    assert "a-host" not in result.stdout + result.stderr


def test_an_added_quiet_line_takes_the_quiet_path_and_is_printed(tmp_path: Path) -> None:
    def setup(git: list[str]) -> None:
        _side_by_side()(git)
        (Path(git[-1]) / "deploy/quiet-deploys.txt").write_text("# a note\nMove x: old misreads\n")
        subprocess.run([*git, "commit", "-qam", "new"], check=True)

    result, _, _ = _deploy(tmp_path, busy=[0], setup=setup, RUNNING_COMMIT="running")

    assert _switch(tmp_path) == QUIET
    assert "deploy/quiet-deploys.txt: Move x: old misreads" in result.stdout


@pytest.mark.parametrize(
    "copies",
    ["old-id false unless-stopped /a\n", "a true always /a\nb true always /b\n"],
    ids=["none runs", "two, neither told to stop"],
)
def test_not_knowing_which_backend_serves_takes_the_quiet_path(tmp_path: Path, copies: str) -> None:
    result, _, _ = _deploy(
        tmp_path, busy=[0], setup=_side_by_side(copies=copies), RUNNING_COMMIT="running"
    )

    assert _switch(tmp_path) == QUIET
    assert "can't tell which backend serves now" in result.stdout


def test_a_new_backend_that_never_answers_is_removed_and_nothing_else_is_touched(
    tmp_path: Path,
) -> None:
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side(),
        RUNNING_COMMIT="running",
        NEW_IS_BROKEN="1",
        NEW_BACKEND_SECONDS="0",
    )

    assert result.returncode not in (0, 75, 76)
    assert _switch(tmp_path) == [*SIDE_BY_SIDE[:4], "new backend removed"]
    assert (tmp_path / "copies").read_text().startswith("old-id true unless-stopped")
    assert "the old one keeps serving" in result.stderr


def test_an_ad_that_starts_during_the_switch_is_waited_for_before_the_worker_restarts(
    tmp_path: Path,
) -> None:
    result, steps, backups = _deploy(
        tmp_path, busy=[0, 0, 1, 0], setup=_side_by_side(), RUNNING_COMMIT="running"
    )

    assert result.returncode == 0, result.stderr
    assert steps[steps.index("dump") + 1 :][:5] == ["check", "up", "check", "sleep", "check"]
    assert _switch(tmp_path) == SIDE_BY_SIDE
    assert len(list(backups.glob("before-deploy-*.sql.gz"))) == 1


def test_an_ad_that_keeps_running_during_the_switch_leaves_nothing_half_done(
    tmp_path: Path,
) -> None:
    result, _, backups = _deploy(
        tmp_path,
        busy=[0, 0, *[1] * 9],
        setup=_side_by_side(),
        RUNNING_COMMIT="running",
        DEPLOY_WAIT_MINUTES="1",
    )

    assert result.returncode == 75
    assert _switch(tmp_path) == [*SIDE_BY_SIDE[:4], "new backend removed"]
    # The database has changed since that save.
    assert len(list(backups.glob("before-deploy-*.sql.gz"))) == 1


@pytest.mark.parametrize("setup", [_side_by_side(), _side_by_side("")], ids=["beside", "quiet"])
def test_a_worker_left_off_is_started_again_or_fails_the_deploy(
    tmp_path: Path, setup: Callable[[list[str]], None]
) -> None:
    """An `up` after a deploy that was cut off can leave it off and still succeed."""
    (tmp_path / "once").mkdir()
    (tmp_path / "never").mkdir()

    once, _, _ = _deploy(
        tmp_path / "once", busy=[0], setup=setup, RUNNING_COMMIT="running", WORKER_OFF="1"
    )
    never, _, _ = _deploy(
        tmp_path / "never", busy=[0], setup=setup, RUNNING_COMMIT="running", WORKER_OFF="99"
    )

    assert once.returncode == 0, once.stderr
    assert "up -d --no-deps worker\n" in (tmp_path / "once/calls.txt").read_text()
    assert never.returncode not in (0, 75, 76)
    assert "NOT RUNNING: worker" in never.stderr


def test_a_page_that_cannot_be_published_fails_the_deploy(tmp_path: Path) -> None:
    result, _, _ = _deploy(
        tmp_path, busy=[0], setup=_side_by_side(), RUNNING_COMMIT="running", PAGE_FAILS="1"
    )

    assert result.returncode not in (0, 75, 76)
    assert _switch(tmp_path) == SIDE_BY_SIDE
    assert "the old page is still served" in result.stderr


def test_a_database_change_that_fails_on_the_quiet_path_starts_the_old_version_again(
    tmp_path: Path,
) -> None:
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_side_by_side(""), BAD_CHANGE="1")

    assert result.returncode not in (0, 75, 76)
    did = _switch(tmp_path)
    assert did[:7] == [*QUIET[:5], "old backend stopped", "old backend started"]
    assert {"old worker started", "old beat started"} <= set(did[7:])
    assert did[7] == "door open"
    assert "The old version was started again" in result.stderr


def test_a_new_backend_that_never_answers_on_the_quiet_path_keeps_nothing_off(
    tmp_path: Path,
) -> None:
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side(""),
        NEW_IS_BROKEN="1",
        NEW_BACKEND_SECONDS="0",
    )

    assert result.returncode not in (0, 75, 76)
    # Asked once more at the end, for one that was only slow.
    assert _switch(tmp_path) == [*QUIET, "ask the new backend"]
    assert _door(tmp_path)[-1] == "reload the door"
    assert "its backend doesn't answer" in result.stderr


def test_the_rest_starts_once_the_new_backend_answers(tmp_path: Path) -> None:
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_side_by_side(""), SLOW_START="2")

    assert result.returncode == 0, result.stderr
    assert _switch(tmp_path) == [*QUIET[:-2], *["ask the new backend"] * 2, *QUIET[-2:]]


def test_a_new_backend_that_was_not_started_is_not_waited_for(tmp_path: Path) -> None:
    """The `up` of everything starts it."""
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_side_by_side(""), BACKEND_UP_FAILS="1")

    assert result.returncode == 0, result.stderr
    assert _switch(tmp_path) == [step for step in QUIET if step != "ask the new backend"]


def test_a_quiet_switch_cut_off_after_the_database_changed_starts_all_of_the_new_version(
    tmp_path: Path,
) -> None:
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_side_by_side(""), LAST_UP_FAILS="1")

    assert result.returncode not in (0, 75, 76)
    assert _switch(tmp_path) == [*QUIET, "all of the new version"]
    assert "Cut off while the new version was starting" in result.stderr
    assert "The new version runs, but its page may be the old one" in result.stderr


def test_a_quiet_switch_cut_off_while_the_worker_stops_leaves_the_backend_alone(
    tmp_path: Path,
) -> None:
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_side_by_side(""), STOP_FAILS="worker-id")

    assert result.returncode not in (0, 75, 76)
    did = _switch(tmp_path)
    assert {"old worker started", "old beat started"} <= set(did)
    assert not {"old backend stopped", "old backend started", "door shut", "door open"} & set(did)


def test_a_commit_from_before_the_migrate_service_applies_its_own_database_changes(
    tmp_path: Path,
) -> None:
    result, _, _ = _deploy(tmp_path, busy=[0], setup=_side_by_side(""), MIGRATE_SERVICE="")

    assert result.returncode == 0, result.stderr
    assert _switch(tmp_path) == ["quiet switch"]


def test_a_table_in_use_to_the_end_is_tried_again_later(tmp_path: Path) -> None:
    """75 has deploy/follow.sh try the same commit again."""
    result, _, backups = _deploy(
        tmp_path, busy=[0], setup=_side_by_side(), RUNNING_COMMIT="running", LOCKED="99"
    )

    assert result.returncode == 75
    assert set(_switch(tmp_path)) == {"database changes"}
    assert not list(backups.glob("*.sql.gz"))


def test_a_door_that_cannot_be_pointed_keeps_the_old_backend_alone(tmp_path: Path) -> None:
    result, _, _ = _deploy(
        tmp_path, busy=[0], setup=_side_by_side(), RUNNING_COMMIT="running", POINTING_FAILS="1"
    )

    assert result.returncode not in (0, 75, 76)
    assert _switch(tmp_path) == [
        *SIDE_BY_SIDE[:6],
        "door to the old backend",
        "new backend removed",
        "worker, beat and mail",
    ]
    assert "already changed to the new one" in result.stderr
    assert (tmp_path / "copies").read_text().startswith("old-id true unless-stopped")


def test_a_database_change_that_fails_leaves_the_old_version_serving(tmp_path: Path) -> None:
    result, _, _ = _deploy(
        tmp_path, busy=[0], setup=_side_by_side(), RUNNING_COMMIT="running", BAD_CHANGE="1"
    )

    assert result.returncode not in (0, 75, 76)
    assert _switch(tmp_path) == ["database changes"]
    assert "column x already exists" in result.stderr
    assert "may hold part of the changes" in result.stderr
    assert "/before-deploy-" in result.stderr


def test_a_database_change_whose_table_is_in_use_is_tried_again(tmp_path: Path) -> None:
    result, _, _ = _deploy(
        tmp_path, busy=[0], setup=_side_by_side(), RUNNING_COMMIT="running", LOCKED="1"
    )

    assert result.returncode == 0, result.stderr
    assert _switch(tmp_path) == ["database changes", *SIDE_BY_SIDE]


STILL_FINISHING = (
    "before-id true no /adforge-backend-1\nold-id true unless-stopped /adforge-backend-3\n"
)


def test_a_backend_still_finishing_from_the_last_deploy_is_waited_for(tmp_path: Path) -> None:
    result, steps, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side(copies=STILL_FINISHING),
        RUNNING_COMMIT="running",
    )

    assert result.returncode == 0, result.stderr
    assert steps[3:7] == ["check", "sleep", "check", "dump"]
    assert _switch(tmp_path) == ["earlier backend told to stop again", *SIDE_BY_SIDE]
    assert "still finishing its requests" in result.stdout


def test_force_waits_for_nothing_and_stays_side_by_side(tmp_path: Path) -> None:
    result, steps, _ = _deploy(
        tmp_path,
        busy=[3],
        setup=_side_by_side(copies=STILL_FINISHING),
        RUNNING_COMMIT="running",
        FORCE="1",
    )

    assert result.returncode == 0, result.stderr
    assert "check" not in steps
    assert _switch(tmp_path) == ["earlier backend removed", *SIDE_BY_SIDE]


WORKER_TOO = [
    *SIDE_BY_SIDE[:4],
    "new worker",
    "new worker's mark to wait",
    "new worker started",
    "ask the new worker",
    "pause",
    "new worker told to take tasks",
    "see whether the new worker takes tasks",
    "old worker never starts again",
    "old worker told to stop",
    "beat and mail",
    *SIDE_BY_SIDE[5:],
]


def test_with_the_worker_side_by_side_nothing_is_waited_for(tmp_path: Path) -> None:
    """Ads are being made and someone is on the app all along."""
    result, steps, _ = _deploy(
        tmp_path,
        busy=[3] * 9,
        setup=_side_by_side("app,worker"),
        PEOPLE="1",
        RUNNING_COMMIT="running",
        NEW_WORKER_ANSWERS="2",
        NEW_WORKER_HEARS="2",
    )

    assert result.returncode == 0, result.stderr
    assert "check" not in steps
    assert "dump" in steps
    answered = WORKER_TOO.index("ask the new worker")
    told = WORKER_TOO.index("new worker told to take tasks")
    assert _switch(tmp_path) == [
        *WORKER_TOO[:answered],
        "ask the new worker",
        *WORKER_TOO[answered : told + 2],
        *WORKER_TOO[told:],
    ]
    # The new one holds back in this run of the machine only.
    boot = Path("/proc/sys/kernel/random/boot_id").read_text()
    assert (tmp_path / "told-to-wait").read_text() == boot
    # Compose would remove one of the two workers if an `up` named the service again.
    calls = tmp_path / "calls.txt"
    assert calls.read_text().count(" worker\n") == 1
    # Docker ends an old worker or backend that isn't done after 30 minutes. The deploy doesn't
    # wait for it.
    until = time.monotonic() + 5
    while not {"docker stop -t 1800 old-worker", "docker stop -t 1900 old-id"} <= set(
        calls.read_text().splitlines()
    ):
        assert time.monotonic() < until
        time.sleep(0.05)


def test_a_new_worker_that_never_answers_leaves_the_old_one_taking_tasks(tmp_path: Path) -> None:
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side("app,worker"),
        RUNNING_COMMIT="running",
        NEW_WORKER_ANSWERS="99",
        NEW_WORKER_SECONDS="0",
    )

    assert result.returncode not in (0, 75, 76)
    # The old one was never told to stop taking tasks. It is told to take them all the same: an
    # earlier deploy may have failed to undo its pause.
    asked = WORKER_TOO.index("ask the new worker") + 1
    assert _switch(tmp_path) == [
        *WORKER_TOO[:asked],
        "new worker removed",
        "resume",
        "new backend removed",
    ]
    assert (tmp_path / "workers").read_text().startswith("old-worker true unless-stopped")
    assert (tmp_path / "copies").read_text().startswith("old-id true unless-stopped")
    assert "The new worker didn't answer" in result.stderr
    assert "the old one keeps serving" in result.stderr


def test_a_new_worker_that_started_but_does_not_answer_finishes_what_it_took(
    tmp_path: Path,
) -> None:
    """One that crashed and started again takes tasks by itself."""
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side("app,worker"),
        RUNNING_COMMIT="running",
        NEW_WORKER_ANSWERS="99",
        NEW_WORKER_SECONDS="0",
        NEW_WORKER_LOG="[INFO/MainProcess] celery@new-worker ready.",
    )

    assert result.returncode not in (0, 75, 76)
    assert _switch(tmp_path)[-2:] == ["resume", "new backend removed"]
    calls = (tmp_path / "calls.txt").read_text()
    assert "docker kill --signal TERM new-worker" in calls
    assert "rm -f new-worker" not in calls


def test_a_new_worker_that_answers_but_takes_no_tasks_puts_the_old_one_back(
    tmp_path: Path,
) -> None:
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side("app,worker"),
        RUNNING_COMMIT="running",
        NEW_WORKER_DEAF="1",
        UNDO_FAILS="1",
    )

    assert result.returncode not in (0, 75, 76)
    told = WORKER_TOO.index("new worker told to take tasks")
    assert _switch(tmp_path) == [
        *WORKER_TOO[:told],
        *WORKER_TOO[told : told + 2] * 3,
        "see whether the new worker takes tasks",
        "new worker removed",
        "resume",
        "resume",
        "new backend removed",
    ]
    assert (tmp_path / "workers").read_text().startswith("old-worker true unless-stopped")
    assert "The new worker doesn't take tasks" in result.stderr


def test_a_jammed_worker_takes_the_quiet_path(tmp_path: Path) -> None:
    """Else the deploy that brings its fix could never go through."""
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side("app,worker"),
        RUNNING_COMMIT="running",
        WORKER_JAMMED="1",
    )

    assert result.returncode == 0, result.stderr
    assert _switch(tmp_path) == QUIET
    assert "the worker doesn't answer" in result.stdout


def test_cut_off_while_it_retires_the_old_worker_it_still_tells_it_to_stop(tmp_path: Path) -> None:
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side("app,worker"),
        RUNNING_COMMIT="running",
        CUT_OFF_AT="old-worker",
    )

    assert result.returncode not in (0, 75, 76)
    assert _switch(tmp_path)[WORKER_TOO.index("old worker never starts again") :] == [
        "old worker never starts again",
        "old worker never starts again",
        "old worker told to stop",
        "new backend removed",
        "beat and mail",
    ]


def test_an_old_worker_that_does_not_say_it_paused_takes_tasks_again(tmp_path: Path) -> None:
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side("app,worker"),
        RUNNING_COMMIT="running",
        WORKER_DEAF="1",
    )

    assert result.returncode not in (0, 75, 76)
    assert _switch(tmp_path) == [
        *WORKER_TOO[: WORKER_TOO.index("pause") + 1],
        "see whether the new worker takes tasks",
        "new worker removed",
        "resume",
        "new backend removed",
    ]


def test_cut_off_once_the_new_worker_takes_tasks_it_keeps_them(tmp_path: Path) -> None:
    """It may have an ad's work in hand by then, which removing it would cut off."""
    result, _, _ = _deploy(
        tmp_path,
        busy=[0],
        setup=_side_by_side("app,worker"),
        RUNNING_COMMIT="running",
        CUT_OFF_AT="taking",
    )

    assert result.returncode not in (0, 75, 76)
    told = WORKER_TOO.index("new worker told to take tasks") + 1
    assert _switch(tmp_path) == [
        *WORKER_TOO[: told + 3],
        "new backend removed",
        "beat and mail",
    ]
    assert "already changed to the new one" in result.stderr


def test_a_worker_still_finishing_from_the_last_deploy_is_waited_for(tmp_path: Path) -> None:
    finishing = (
        "before-worker true no /adforge-worker-1\nold-worker true always /adforge-worker-2\n"
    )

    result, steps, _ = _deploy(
        tmp_path,
        busy=[3] * 9,
        setup=_side_by_side("app,worker", workers=finishing),
        RUNNING_COMMIT="running",
    )

    # Never asks about ads, before or after the save.
    assert steps[3:5] == ["sleep", "dump"]
    assert "check" not in steps
    assert _switch(tmp_path)[:2] == ["earlier worker told to stop again", "database changes"]
    assert "the worker from before the last deploy is still finishing its tasks" in result.stdout


def test_force_removes_a_worker_still_finishing(tmp_path: Path) -> None:
    finishing = (
        "before-worker true no /adforge-worker-1\nold-worker true always /adforge-worker-2\n"
    )

    result, steps, _ = _deploy(
        tmp_path,
        busy=[3] * 9,
        setup=_side_by_side("app,worker", workers=finishing),
        RUNNING_COMMIT="running",
        FORCE="1",
    )

    assert steps[3] == "dump"
    assert _switch(tmp_path)[:2] == ["earlier worker removed", "database changes"]


def test_not_knowing_which_worker_takes_the_tasks_takes_the_quiet_path(tmp_path: Path) -> None:
    two = "a true always /adforge-worker-1\nb true always /adforge-worker-2\n"

    result, steps, _ = _deploy(
        tmp_path,
        busy=[1, 0, 0],
        setup=_side_by_side("app,worker", workers=two),
        RUNNING_COMMIT="running",
    )

    assert _switch(tmp_path) == QUIET
    # The quiet path waits as ever.
    assert steps[2:5] == ["check", "sleep", "check"]
    assert "can't tell which worker takes the tasks now" in result.stdout


def test_a_quiet_line_only_the_workers_commit_has_takes_the_quiet_path(tmp_path: Path) -> None:
    """After a deploy that failed once the worker had changed, it runs newer code than the
    backend: going back from there needs a quiet app too."""

    def setup(git: list[str]) -> None:
        _side_by_side("app,worker")(git)
        lines = Path(git[-1]) / "deploy/quiet-deploys.txt"
        lines.write_text("# a note\nMove x: old misreads\n")
        subprocess.run([*git, "commit", "-qam", "newer"], check=True)
        subprocess.run([*git, "tag", "newer"], check=True)
        subprocess.run([*git, "checkout", "-q", "running"], check=True)

    result, _, _ = _deploy(
        tmp_path, busy=[0], setup=setup, RUNNING_COMMIT="running", WORKER_COMMIT="newer"
    )

    assert _switch(tmp_path) == QUIET
    assert "deploy/quiet-deploys.txt: Move x: old misreads" in result.stdout


def _services() -> dict[str, dict[str, object]]:
    services = yaml.safe_load((ROOT / "deploy/compose.yml").read_text())["services"]
    assert isinstance(services, dict)
    return services


def test_a_page_only_deploy_leaves_nothing_of_the_door_changed() -> None:
    """Compose recreates a service whose image or definition changed: the door's image is
    Caddy's own at a fixed version, and nothing in it names the build. The page goes in before a
    door that starts for the first time."""
    services = _services()
    web, page = services["web"], services["page"]

    assert "build" not in web
    assert re.fullmatch(r"caddy:\d+\.\d+\.\d+", str(web["image"]))
    assert "GIT_COMMIT" not in str(web)
    # The scripts' address on the machine is the door's too, and only the machine's.
    assert "127.0.0.1:8000:8001" in str(web["ports"])
    assert "ports" not in services["backend"]
    # Not on the backend: a database change that fails must not take the page down.
    assert "depends_on" not in page
    assert web["depends_on"] == {"page": {"condition": "service_completed_successfully"}}


def test_the_two_workers_of_a_switch_share_the_cut_out_models_lock() -> None:
    """Each run of it takes 7 GB, and a lock in a container's own /tmp holds only there."""
    worker = _services()["worker"]

    assert "media:/app/media" in str(worker["volumes"])
    assert "/app/media/" in str(worker["environment"]["CUT_OUT_LOCK"])  # type: ignore[index]


def test_every_up_applies_the_database_changes_before_the_new_code_starts() -> None:
    """The quiet path, a new machine and the deploy that brings this layout (which still runs
    the old deploy.sh) have nothing else that does."""
    services = _services()

    assert "python manage.py migrate" in str(services["migrate"]["command"])
    for name in ("backend", "worker", "beat", "mail"):
        needs = services[name]["depends_on"]
        assert isinstance(needs, dict)
        assert needs["migrate"] == {"condition": "service_completed_successfully"}
