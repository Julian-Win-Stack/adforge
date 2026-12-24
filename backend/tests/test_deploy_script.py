"""Run deploy/deploy.sh with a fake docker: it builds, waits, saves, checks again, then
restarts."""

import fcntl
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]

# Logs every call. `ps --status running` names the running services; the busy check reads the
# next count from busy-counts (one per line, 0 once they run out); pg_dump fails when told to.
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
args=" $* "
[[ "$args" == *" up -d "* ]] && echo "${GIT_COMMIT-unset}|${GIT_BRANCH-unset}" > "$CODE"
if [[ "$args" == *" ps --status running "* ]]; then
  printf 'backend\ndb\n'
elif [[ "$args" == *" exec -T backend "* ]]; then
  [[ "${BROKEN:-0}" == 1 ]] && { echo "Error: service backend is not running" >&2; exit 1; }
  count=$(head -n 1 "$BUSY_COUNTS" 2>/dev/null)
  sed -i 1d "$BUSY_COUNTS" 2>/dev/null
  count=${count:-0}
  echo "Imported nothing"
  echo "$count $count producers and 0 steps are working; 0 people used the app"
elif [[ "$args" == *" run --rm --no-deps -T backend "* ]]; then
  [[ "${MIGRATIONS_MISSING:-0}" == 1 ]] && { echo "Migrations for 'chat':"; exit 1; }
  echo "No changes detected"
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

FAKE_SLEEP = """#!/usr/bin/env bash
echo "sleep $*" >> "$CALLS"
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


def test_a_commit_from_before_the_page_folder_still_deploys(tmp_path: Path) -> None:
    """Going back to an older commit runs this script on a compose file with no page service."""
    result, _, _ = _deploy(tmp_path, busy=[0])

    assert result.returncode == 0, result.stderr
    assert _door(tmp_path) == ["up"]


def _services() -> dict[str, dict[str, object]]:
    services = yaml.safe_load((ROOT / "deploy/compose.yml").read_text())["services"]
    assert isinstance(services, dict)
    return services


def test_a_page_only_deploy_leaves_nothing_of_the_door_changed() -> None:
    """Compose recreates a service whose image or definition changed: the door's image is
    Caddy's own at a fixed version, and nothing in it names the build. The page goes in after
    the backend's step, and before a door that starts for the first time."""
    services = _services()
    web, page = services["web"], services["page"]

    assert "build" not in web
    assert re.fullmatch(r"caddy:\d+\.\d+\.\d+", str(web["image"]))
    assert "GIT_COMMIT" not in str(web)
    assert page["depends_on"] == ["backend"]
    assert web["depends_on"] == {
        "backend": {"condition": "service_started"},
        "page": {"condition": "service_completed_successfully"},
    }
