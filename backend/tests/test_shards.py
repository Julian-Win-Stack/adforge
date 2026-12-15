from pathlib import Path

import pytest

from .shards import (
    FileSeconds,
    blend_seconds,
    measured_seconds,
    one_shard,
    parse_shard,
    seconds_from_reports,
    weigh_tests,
    write_seconds,
)

WEIGHTS = {
    "a.py::t1": 900.0,
    "b.py::t1": 500.0,
    "c.py::t1": 400.0,
    "d.py::t1": 300.0,
    "e.py::t1": 3.0,
    "f.py::t1": 1.0,
}


@pytest.mark.parametrize("shards", [1, 2, 3, 4, 7])
def test_every_test_runs_in_exactly_one_shard(shards: int) -> None:
    taken = [one_shard(WEIGHTS, shard, shards) for shard in range(1, shards + 1)]

    assert sorted(test for tests in taken for test in tests) == sorted(WEIGHTS)


def test_every_shard_works_out_the_same_split_whatever_order_it_collected_in() -> None:
    # Ties are broken by test id, so equal weights land the same way every time.
    tied = {f"tests/test_{n}.py::t": 2.0 for n in range(12)}
    backwards = dict(reversed(tied.items()))

    assert [one_shard(tied, shard, 5) for shard in range(1, 6)] == [
        one_shard(backwards, shard, 5) for shard in range(1, 6)
    ]


def test_the_heaviest_tests_go_to_different_shards() -> None:
    assert [one_shard(WEIGHTS, shard, 2) for shard in (1, 2)] == [
        {"a.py::t1", "d.py::t1"},
        {"b.py::t1", "c.py::t1", "e.py::t1", "f.py::t1"},
    ]


def test_a_heavy_files_tests_are_dealt_over_several_shards() -> None:
    heavy = {f"tests/test_big.py::test_{n}": 100.0 for n in range(8)}
    light = {f"tests/test_small.py::test_{n}": 1.0 for n in range(8)}

    shards_used = [
        shard
        for shard in range(1, 5)
        if any(test in heavy for test in one_shard(heavy | light, shard, 4))
    ]

    assert shards_used == [1, 2, 3, 4]


def test_a_known_test_weighs_its_own_seconds() -> None:
    measured = {"tests/test_a.py": FileSeconds({"test_x": 30.0, "TestY::test_z[1]": 2.0}, 16.0)}
    tests = [("tests/test_a.py::test_x", True), ("tests/test_a.py::TestY::test_z[1]", True)]

    assert weigh_tests(tests, measured) == {
        "tests/test_a.py::test_x": 30.0,
        "tests/test_a.py::TestY::test_z[1]": 2.0,
    }


def test_an_unknown_test_weighs_its_files_average_and_an_unknown_files_are_guessed() -> None:
    measured = {"tests/test_a.py": FileSeconds({"test_x": 30.0, "test_y": 10.0}, 20.0)}
    tests = [
        ("tests/test_a.py::test_new", False),
        ("tests/test_b.py::test_commits", True),
        ("tests/test_b.py::test_quick", False),
    ]

    assert weigh_tests(tests, measured) == {
        "tests/test_a.py::test_new": 20.0,
        "tests/test_b.py::test_commits": 5.0,
        "tests/test_b.py::test_quick": 0.05,
    }


def test_a_whole_runs_reports_give_each_tests_seconds_by_file(tmp_path: Path) -> None:
    for name, cases in {
        "1.xml": [("tests.test_shards", "test_a", 1.5), ("tests.test_shards", "test_b[x-1]", 2.0)],
        "2.xml": [("tests.test_one_agent_filmed_scene_floor.TestFloor", "test_c", 3.0)],
    }.items():
        rows = "".join(f'<testcase classname="{c}" name="{n}" time="{t}"/>' for c, n, t in cases)
        (tmp_path / name).write_text(f"<testsuites><testsuite>{rows}</testsuite></testsuites>")

    assert seconds_from_reports([tmp_path / "1.xml", tmp_path / "2.xml"]) == {
        "tests/test_one_agent_filmed_scene_floor.py": {"TestFloor::test_c": 3.0},
        "tests/test_shards.py": {"test_a": 1.5, "test_b[x-1]": 2.0},
    }


def test_kept_seconds_are_read_back_as_written_and_none_kept_reads_as_none(
    tmp_path: Path,
) -> None:
    kept = tmp_path / "test_seconds.json"
    assert measured_seconds(kept) == {}

    write_seconds({"tests/test_a.py": {"test_x": 12.5, "TestY::test_z[a b]": 0.5}}, kept)

    assert measured_seconds(kept) == {
        "tests/test_a.py": FileSeconds({"test_x": 12.5, "TestY::test_z[a b]": 0.5}, 6.5)
    }


def test_a_file_kept_by_file_reads_as_its_average_per_test(tmp_path: Path) -> None:
    # The committed fallback, and caches written before seconds were kept per test.
    kept = tmp_path / "test_seconds.json"
    kept.write_text('{\n"tests/test_a.py": [12.0, 3]\n}\n')

    assert measured_seconds(kept) == {"tests/test_a.py": FileSeconds({}, 4.0)}


def test_a_shard_is_counted_from_one() -> None:
    assert parse_shard("2/4") == (2, 4)
    for wrong in ("0/4", "5/4", "4"):
        with pytest.raises(ValueError):
            parse_shard(wrong)


def test_new_seconds_are_averaged_with_the_kept_ones_per_test() -> None:
    # test_x is averaged; test_new and test_b.py are new; test_gone and test_c.py are gone.
    kept = {
        "tests/test_a.py": FileSeconds({"test_x": 10.0, "test_gone": 4.0}, 7.0),
        "tests/test_c.py": FileSeconds({"test_y": 9.0}, 9.0),
    }
    now = {
        "tests/test_a.py": {"test_x": 20.0, "test_new": 3.0},
        "tests/test_b.py": {"test_z": 4.0},
    }

    assert blend_seconds(kept, now) == {
        "tests/test_a.py": {"test_x": 15.0, "test_new": 3.0},
        "tests/test_b.py": {"test_z": 4.0},
    }
