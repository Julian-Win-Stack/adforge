from pathlib import Path

import pytest

from .shards import (
    blend_seconds,
    file_weights,
    files_of_shard,
    measured_seconds,
    parse_shard,
    seconds_from_reports,
    write_seconds,
)

WEIGHTS = {"a.py": 900.0, "b.py": 500.0, "c.py": 400.0, "d.py": 300.0, "e.py": 3.0, "f.py": 1.0}


@pytest.mark.parametrize("shards", [1, 2, 3, 4, 7])
def test_every_file_runs_in_exactly_one_shard(shards: int) -> None:
    taken = [files_of_shard(WEIGHTS, shard, shards) for shard in range(1, shards + 1)]

    assert sorted(file for files in taken for file in files) == sorted(WEIGHTS)


def test_the_heaviest_files_go_to_different_shards() -> None:
    assert [files_of_shard(WEIGHTS, shard, 2) for shard in (1, 2)] == [
        {"a.py", "d.py"},
        {"b.py", "c.py", "e.py", "f.py"},
    ]


def test_a_measured_file_weighs_its_seconds_scaled_to_its_tests_now() -> None:
    # a.py had 4 tests taking 80 s and has 2 now; b.py was never measured.
    tests = [("a.py", True), ("a.py", True), ("b.py", True), ("b.py", False)]

    assert file_weights(tests, {"a.py": (80.0, 4)}) == {"a.py": 40.0, "b.py": 5.05}


def test_a_whole_runs_reports_give_each_files_seconds_and_tests(tmp_path: Path) -> None:
    for name, cases in {
        "1.xml": [("tests.test_shards", 1.5), ("tests.test_shards", 2.0)],
        "2.xml": [("tests.test_one_agent_filmed_scene_floor.TestFloor", 3.0)],
    }.items():
        rows = "".join(f'<testcase classname="{c}" name="t" time="{t}"/>' for c, t in cases)
        (tmp_path / name).write_text(f"<testsuites><testsuite>{rows}</testsuite></testsuites>")

    assert seconds_from_reports([tmp_path / "1.xml", tmp_path / "2.xml"]) == {
        "tests/test_one_agent_filmed_scene_floor.py": (3.0, 1),
        "tests/test_shards.py": (3.5, 2),
    }


def test_kept_seconds_are_read_back_as_written_and_none_kept_reads_as_none(
    tmp_path: Path,
) -> None:
    kept = tmp_path / "test_seconds.json"
    assert measured_seconds(kept) == {}

    write_seconds({"tests/test_a.py": (12.5, 3)}, kept)

    assert measured_seconds(kept) == {"tests/test_a.py": (12.5, 3)}


def test_a_shard_is_counted_from_one() -> None:
    assert parse_shard("2/4") == (2, 4)
    for wrong in ("0/4", "5/4", "4"):
        with pytest.raises(ValueError):
            parse_shard(wrong)


def test_new_seconds_are_averaged_with_the_kept_ones_per_test() -> None:
    # a.py: 2 tests took 100 s before, 3 tests take 210 s now -> 60 s a test on average, x3.
    # b.py is new; c.py is gone.
    kept = {"tests/test_a.py": (100.0, 2), "tests/test_c.py": (9.0, 1)}
    now = {"tests/test_a.py": (210.0, 3), "tests/test_b.py": (4.0, 2)}

    assert blend_seconds(kept, now) == {"tests/test_a.py": (180.0, 3), "tests/test_b.py": (4.0, 2)}
