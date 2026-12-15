"""Which tests a run takes: all of them, or one CI shard of them.

Tests that commit to the database (`django_db(transaction=True)`, nearly every chat test) take
almost all of the suite's time, so they are marked `slow`, and `-m "not slow"` is the fast run.

CI splits the suite into shards (`TEST_SHARD=2/24`), each run on its own machine. Every shard
collects the same tests, so each works out the same split by itself: test by test, heaviest
first, each onto the shard with the least weight so far, ties broken by test id. Whole files are
not kept together: one picture-heavy file runs 50% longer on one run than another, and dealt
whole it made its one shard the run's slowest. A test weighs the seconds it took on recent runs
(`test_seconds.json`); a test those runs never saw weighs the average of its file's known tests,
and a file they never saw is guessed from its tests: 5 s for a slow one, a twentieth of a second
for a fast one, about what they cost on average.

`python -m tests.shards report.xml ...` writes `test_seconds.json` again from the JUnit reports
of a whole run, averaged with the seconds already there (`blend_seconds`). CI does that after
every green main run and keeps the file in its cache; each later run picks the newest one once
and hands that same file to all its shards (`.github/workflows/ci.yml`), so the committed file
is only the fallback. It keeps each file's seconds and test count (`[seconds, tests]`), which
reads as the same seconds for every test of the file, so it stays small."""

import heapq
import json
import sys
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

SECONDS_FILE = Path(__file__).with_name("test_seconds.json")
SLOW_SECONDS = 5.0
FAST_SECONDS = 0.05


def parse_shard(value: str) -> tuple[int, int]:
    """`"2/4"` is shard 2 of 4, counted from 1."""
    number, _, count = value.partition("/")
    shard, shards = int(number), int(count)
    if not 1 <= shard <= shards:
        raise ValueError(f"TEST_SHARD={value!r} is not a shard like 2/4")
    return shard, shards


class FileSeconds(NamedTuple):
    """One test file's measured seconds: each known test's, by its id within the file
    (`test_x`, `TestY::test_z[1]`), and what a test of the file not among them weighs."""

    tests: dict[str, float]
    average: float


def weigh_tests(
    tests: Iterable[tuple[str, bool]], measured: Mapping[str, FileSeconds]
) -> dict[str, float]:
    """Each test's weight, from its (test id, is slow) pair and the seconds measured before."""
    weights = {}
    for test, slow in tests:
        file, _, name = test.partition("::")
        if file in measured:
            seconds = measured[file]
            weights[test] = seconds.tests.get(name, seconds.average)
        else:
            weights[test] = SLOW_SECONDS if slow else FAST_SECONDS
    return weights


def one_shard(weights: Mapping[str, float], shard: int, shards: int) -> set[str]:
    """The tests shard `shard` of `shards` runs. Every test is in exactly one shard."""
    loads = [(0.0, number) for number in range(shards)]
    taken: list[set[str]] = [set() for _ in range(shards)]
    for test in sorted(weights, key=lambda test: (-weights[test], test)):
        load, lightest = heapq.heappop(loads)
        taken[lightest].add(test)
        heapq.heappush(loads, (load + weights[test], lightest))
    return taken[shard - 1]


def measured_seconds(path: Path = SECONDS_FILE) -> dict[str, FileSeconds]:
    """Each test file's seconds on the runs `path` was written from. A file kept by file
    (`[seconds, tests]`) gives no test its own seconds, only the file's average."""
    if not path.exists():
        return {}
    measured = {}
    for file, kept in json.loads(path.read_text()).items():
        if isinstance(kept, dict):
            tests = {name: float(seconds) for name, seconds in kept.items()}
            measured[file] = FileSeconds(tests, sum(tests.values()) / max(len(tests), 1))
        else:
            seconds, count = kept
            measured[file] = FileSeconds({}, float(seconds) / max(int(count), 1))
    return measured


def seconds_from_reports(reports: Iterable[Path]) -> dict[str, dict[str, float]]:
    """Each test's seconds, by file, from a whole run's JUnit reports."""
    found: dict[str, dict[str, float]] = {}
    for report in reports:
        for case in ElementTree.parse(report).getroot().iter("testcase"):
            file, name = _test_of(case.get("classname", ""), case.get("name", ""))
            tests = found.setdefault(file, {})
            tests[name] = tests.get(name, 0) + float(case.get("time") or 0)
    return {file: found[file] for file in sorted(found)}


def _test_of(classname: str, name: str) -> tuple[str, str]:
    """A report's test as its file and its id within the file: class name `tests.test_x.TestY`
    and name `test_z[1]` are `tests/test_x.py` and `TestY::test_z[1]`, as in pytest's test id."""
    parts = classname.split(".")
    for end in range(len(parts), 0, -1):
        file = "/".join(parts[:end]) + ".py"
        if (_BACKEND / file).is_file():
            return file, "::".join([*parts[end:], name])
    return "/".join(parts) + ".py", name


_BACKEND = Path(__file__).parent.parent


def blend_seconds(
    kept: Mapping[str, FileSeconds], now: Mapping[str, Mapping[str, float]]
) -> dict[str, dict[str, float]]:
    """Each test's seconds now, averaged with what was kept for it: picture-heavy tests take up
    to half again as long on one run as on another, by what shares their machine, and the
    average of several runs predicts the next better than any one run. A new test keeps its
    seconds now; tests gone now drop out."""
    blended = {}
    for file, tests in now.items():
        known = kept[file].tests if file in kept else {}
        blended[file] = {
            name: round((known[name] + seconds) / 2 if name in known else seconds, 3)
            for name, seconds in tests.items()
        }
    return blended


def write_seconds(found: Mapping[str, Mapping[str, float]], path: Path = SECONDS_FILE) -> None:
    """Keep each test's seconds, a line per file, where `measured_seconds` reads them."""
    rows = (f"{json.dumps(file)}: {json.dumps(dict(tests))}" for file, tests in found.items())
    path.write_text("{\n" + ",\n".join(rows) + "\n}\n")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Give the JUnit reports of a whole run: python -m tests.shards a.xml ...")
    found = seconds_from_reports(Path(report) for report in sys.argv[1:])
    write_seconds(blend_seconds(measured_seconds(), found))
    print(f"Wrote {sum(map(len, found.values()))} tests' seconds to {SECONDS_FILE}")
