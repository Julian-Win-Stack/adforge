"""Run deploy/publish-page.sh on plain folders with a fake caddy: what the door serves before
and after a new page goes in."""

import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DAY = 24 * 60 * 60

FAKE_CADDY = """#!/usr/bin/env bash
if grep -q broken "$NEW/Caddyfile"; then echo "unrecognized directive: broken" >&2; exit 1; fi
"""


def _publish(tmp_path: Path, build: str, *args: str, rules: str = "rules") -> int:
    """Publish a page whose one asset is named after the build."""
    new = tmp_path / f"new-{build}"
    (new / "site/assets").mkdir(parents=True, exist_ok=True)
    (new / "site/index.html").write_text(f"page {build}")
    (new / "site/version.json").write_text(build)
    (new / f"site/assets/{build}.js").write_text(f"code {build}")
    (new / "website").mkdir(exist_ok=True)
    (new / "website/index.html").write_text(f"website {build}")
    (new / "Caddyfile").write_text(f"{rules} {build}")
    caddy = tmp_path / "bin/caddy"
    caddy.parent.mkdir(exist_ok=True)
    caddy.write_text(FAKE_CADDY)
    caddy.chmod(0o755)
    (tmp_path / "rules").mkdir(exist_ok=True)
    (tmp_path / "page").mkdir(exist_ok=True)
    return subprocess.run(
        ["sh", str(ROOT / "deploy/publish-page.sh"), *args],
        env={
            **os.environ,
            "PATH": f"{caddy.parent}:{os.environ['PATH']}",
            "NEW": str(new),
            "PAGE": str(tmp_path / "page"),
            "RULES": str(tmp_path / "rules"),
        },
        timeout=60,
    ).returncode


def _served(tmp_path: Path) -> tuple[str, str, str, str]:
    now = tmp_path / "page/current"
    return (
        (now / "site/index.html").read_text(),
        (now / "site/version.json").read_text(),
        (now / "website/index.html").read_text(),
        (tmp_path / "rules/Caddyfile").read_text(),
    )


def _assets(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "page/assets").iterdir())


def _age(tmp_path: Path, asset: str, days: int) -> None:
    then = time.time() - days * DAY
    os.utime(tmp_path / "page/assets" / asset, (then, then))


def test_a_new_page_takes_over_and_the_last_ones_files_stay(tmp_path: Path) -> None:
    assert _publish(tmp_path, "one") == 0
    assert _publish(tmp_path, "two") == 0

    assert _served(tmp_path) == ("page two", "two", "website two", "rules two")
    assert _assets(tmp_path) == ["one.js", "two.js"]
    # Only the served page is kept whole.
    assert len(list((tmp_path / "page/builds").iterdir())) == 1


def test_a_files_seven_days_start_when_its_page_is_replaced(tmp_path: Path) -> None:
    """A page can be live for weeks; a tab opened on its last day still needs its files."""
    _publish(tmp_path, "one")
    _age(tmp_path, "one.js", 30)

    _publish(tmp_path, "two")
    assert _assets(tmp_path) == ["one.js", "two.js"]

    _age(tmp_path, "one.js", 9)
    _age(tmp_path, "two.js", 9)
    _publish(tmp_path, "two")
    assert _assets(tmp_path) == ["two.js"]


def test_a_replaced_pages_files_are_kept_for_all_seven_days(tmp_path: Path) -> None:
    _publish(tmp_path, "one")
    _publish(tmp_path, "two")
    _age(tmp_path, "one.js", 6)

    _publish(tmp_path, "two")

    assert _assets(tmp_path) == ["one.js", "two.js"]


def test_going_back_to_an_earlier_page_keeps_its_files(tmp_path: Path) -> None:
    _publish(tmp_path, "one")
    _publish(tmp_path, "two")
    _age(tmp_path, "one.js", 9)

    _publish(tmp_path, "one")

    assert _served(tmp_path)[0] == "page one"
    assert _assets(tmp_path) == ["one.js", "two.js"]


def test_broken_rules_change_nothing(tmp_path: Path) -> None:
    _publish(tmp_path, "one")

    assert _publish(tmp_path, "two", rules="broken") != 0

    assert _served(tmp_path) == ("page one", "one", "website one", "rules one")


def test_a_check_only_reads_the_rules(tmp_path: Path) -> None:
    assert _publish(tmp_path, "one", "check") == 0
    assert _publish(tmp_path, "two", "check", rules="broken") != 0

    assert not list((tmp_path / "page").iterdir())
    assert not list((tmp_path / "rules").iterdir())


def test_publishing_leaves_the_door_at_the_new_backend_only_beside_an_old_one(
    tmp_path: Path,
) -> None:
    """After the quiet path there is one backend again, by its usual name."""
    _publish(tmp_path, "one")
    door = tmp_path / "rules/backend"
    assert door.read_text() == "backend\n"

    door.write_text("adforge-backend-2\n")
    assert _publish(tmp_path, "two", "beside") == 0
    assert door.read_text() == "adforge-backend-2\n"

    _publish(tmp_path, "three")
    assert door.read_text() == "backend\n"
