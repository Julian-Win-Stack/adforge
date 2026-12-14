"""How many test-seconds a PR adds to every later CI run.

Counted by test, not by the run's total, which moves more from run to run than one PR adds: a
PR's added time is the seconds of its tests whose ids main's newest green run did not have.
CI keeps main's ids (`save`) and writes the report into every PR run's summary (`report`), and
into one PR comment when a PR adds a lot (`.github/workflows/ci.yml`). Nothing is ever failed
for it.

`python -m tests.added_time save ids.json report.xml ...` keeps a whole run's test ids.
`python -m tests.added_time report ids.json comment.md report.xml ...` prints the report, writes
it to `comment.md`, and on CI sets the step output `comment` to whether a new comment is worth it
(a comment posted earlier is updated either way)."""

import json
import os
import sys
import xml.etree.ElementTree as ElementTree
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

COMMENT_TOTAL_SECONDS = 60.0
COMMENT_TEST_SECONDS = 20.0
MARKER = "<!-- added-test-time -->"


class Timed(NamedTuple):
    seconds: float
    commits: bool


def timings_of_reports(reports: Iterable[Path]) -> dict[str, Timed]:
    """Each test's seconds, and whether it commits to the database (conftest marks those)."""
    found = {}
    for path in reports:
        for case in ElementTree.parse(path).getroot().iter("testcase"):
            commits = any(prop.get("name") == "commits" for prop in case.iter("property"))
            test_id = f"{case.get('classname', '')}::{case.get('name', '')}"
            found[test_id] = Timed(float(case.get("time") or 0), commits)
    return found


def added_tests(pr: Mapping[str, Timed], main_ids: Collection[str]) -> list[tuple[str, Timed]]:
    """The PR's tests main does not have, slowest first."""
    new = [(test_id, test) for test_id, test in pr.items() if test_id not in main_ids]
    return sorted(new, key=lambda pair: (-pair[1].seconds, pair[0]))


def worth_a_comment(added: list[tuple[str, Timed]]) -> bool:
    total = sum(test.seconds for _, test in added)
    slowest = max((test.seconds for _, test in added), default=0.0)
    return total >= COMMENT_TOTAL_SECONDS or slowest > COMMENT_TEST_SECONDS


def report(added: list[tuple[str, Timed]]) -> str:
    if not added:
        return "### Test time this PR adds\n\nNo new tests.\n"
    total = sum(test.seconds for _, test in added)
    commits = sum(test.commits for _, test in added)
    rows = "".join(
        f"| {test.seconds:.1f} s | {'yes' if test.commits else 'no'} | `{test_id}` |\n"
        for test_id, test in added[:5]
    )
    return (
        "### Test time this PR adds\n\n"
        f"**{total:.1f} test-seconds** added by **{len(added)} new tests**, "
        f"{commits} of them commit to the database. Every later CI run pays this.\n\n"
        "| Seconds | Commits | Slowest new tests |\n|---|---|---|\n"
        f"{rows}\n"
        "One chat test per main flow: add to the chat test that already walks it. Every other "
        "case gets the smallest direct test that can fail for that reason (AGENTS.md, Testing).\n"
    )


def _main(args: list[str]) -> None:
    if len(args) >= 3 and args[0] == "save":
        ids = sorted(timings_of_reports(Path(path) for path in args[2:]))
        Path(args[1]).write_text(json.dumps(ids) + "\n")
        print(f"Kept {len(ids)} test ids in {args[1]}")
    elif len(args) >= 4 and args[0] == "report":
        main_ids = set(json.loads(Path(args[1]).read_text()))
        added = added_tests(timings_of_reports(Path(path) for path in args[3:]), main_ids)
        text = report(added)
        print(text)
        Path(args[2]).write_text(f"{MARKER}\n{text}")
        if outputs := os.environ.get("GITHUB_OUTPUT"):
            with open(outputs, "a") as file:
                file.write(f"comment={'true' if worth_a_comment(added) else 'false'}\n")
    else:
        raise SystemExit(
            "python -m tests.added_time save ids.json report.xml ...\n"
            "python -m tests.added_time report ids.json comment.md report.xml ..."
        )


if __name__ == "__main__":
    _main(sys.argv[1:])
