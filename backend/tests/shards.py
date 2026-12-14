"""Which tests a run takes: all of them, or one CI shard of them.

Tests that commit to the database (`django_db(transaction=True)`, nearly every chat test) take
almost all of the suite's time, so they are marked `slow`, and `-m "not slow"` is the fast run.

CI splits the suite into shards (`TEST_SHARD=2/24`), each run on its own machine. Every shard
collects the same tests, so each works out the same split by itself: whole files, heaviest
first, each onto the shard with the least weight so far. A file weighs the seconds its tests
took on a recent run (`test_seconds.json`), scaled by how many tests it has now. A file that
run never saw is guessed from its tests: 5 s for a slow one, a twentieth of a second for a
fast one, about what they cost on average.

`python -m tests.shards report.xml ...` writes `test_seconds.json` again from the JUnit reports
of a whole run, averaged with the seconds already there (`blend_seconds`). CI does that after
every green main run and keeps the file in its cache; each later run picks the newest one once
and hands that same file to all its shards (`.github/workflows/ci.yml`), so the committed file
is only the fallback."""

import json
import sys
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Mapping
from pathlib import Path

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


def file_weights(
    tests: Iterable[tuple[str, bool]], measured: Mapping[str, tuple[float, int]]
) -> dict[str, float]:
    """Each file's weight, from its tests' (file, is slow) pairs and the seconds and test
    count each file had on a measured run."""
    guessed: dict[str, float] = {}
    counts: dict[str, int] = {}
    for file, slow in tests:
        guessed[file] = guessed.get(file, 0) + (SLOW_SECONDS if slow else FAST_SECONDS)
        counts[file] = counts.get(file, 0) + 1
    weights = {}
    for file, guess in guessed.items():
        if file in measured:
            seconds, tests_then = measured[file]
            weights[file] = seconds * counts[file] / max(tests_then, 1)
        else:
            weights[file] = guess
    return weights


def files_of_shard(weights: Mapping[str, float], shard: int, shards: int) -> set[str]:
    """The files shard `shard` of `shards` runs. Every file is in exactly one shard."""
    loads = [0.0] * shards
    taken: list[set[str]] = [set() for _ in range(shards)]
    for file in sorted(weights, key=lambda file: (-weights[file], file)):
        lightest = loads.index(min(loads))
        loads[lightest] += weights[file]
        taken[lightest].add(file)
    return taken[shard - 1]


def measured_seconds(path: Path = SECONDS_FILE) -> dict[str, tuple[float, int]]:
    """Each file's seconds and test count on the run `path` was written from."""
    if not path.exists():
        return {}
    return {
        file: (float(seconds), int(tests))
        for file, (seconds, tests) in json.loads(path.read_text()).items()
    }


def seconds_from_reports(reports: Iterable[Path]) -> dict[str, tuple[float, int]]:
    """Each test file's seconds and test count, from a whole run's JUnit reports."""
    seconds: dict[str, float] = {}
    counts: dict[str, int] = {}
    for report in reports:
        for case in ElementTree.parse(report).getroot().iter("testcase"):
            file = _file_of(case.get("classname", ""))
            seconds[file] = seconds.get(file, 0) + float(case.get("time") or 0)
            counts[file] = counts.get(file, 0) + 1
    return {file: (round(seconds[file], 1), counts[file]) for file in sorted(seconds)}


def _file_of(classname: str) -> str:
    """The test file a report's class name is in: `tests.test_x` or `tests.test_x.TestY`."""
    parts = classname.split(".")
    for end in range(len(parts), 0, -1):
        file = "/".join(parts[:end]) + ".py"
        if (_BACKEND / file).is_file():
            return file
    return "/".join(parts) + ".py"


_BACKEND = Path(__file__).parent.parent


def blend_seconds(
    kept: Mapping[str, tuple[float, int]], now: Mapping[str, tuple[float, int]]
) -> dict[str, tuple[float, int]]:
    """Each file's seconds now, averaged per test with what was kept: picture-heavy files take
    up to half again as long on one run as on another, by what shares their machine, and the
    average of several runs predicts the next better than any one run. Files gone now drop out."""
    blended = {}
    for file, (seconds, tests) in now.items():
        if file in kept and tests:
            kept_seconds, kept_tests = kept[file]
            per_test = (kept_seconds / max(kept_tests, 1) + seconds / tests) / 2
            seconds = round(per_test * tests, 1)
        blended[file] = (seconds, tests)
    return blended


def write_seconds(found: Mapping[str, tuple[float, int]], path: Path = SECONDS_FILE) -> None:
    """Keep each file's seconds and test count where `measured_seconds` reads them."""
    rows = (f"{json.dumps(file)}: [{seconds}, {tests}]" for file, (seconds, tests) in found.items())
    path.write_text("{\n" + ",\n".join(rows) + "\n}\n")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Give the JUnit reports of a whole run: python -m tests.shards a.xml ...")
    found = seconds_from_reports(Path(report) for report in sys.argv[1:])
    write_seconds(blend_seconds(measured_seconds(), found))
    print(f"Wrote {len(found)} files' seconds to {SECONDS_FILE}")
