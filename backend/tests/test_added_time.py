from pathlib import Path

from .added_time import (
    Timed,
    added_tests,
    modules_of_changed_files,
    report,
    timings_of_reports,
    worth_a_comment,
)


def _reports(folder: Path, cases: list[tuple[str, str, float, bool]]) -> list[Path]:
    rows = "".join(
        f'<testcase classname="{classname}" name="{name}" time="{seconds}">'
        + ('<properties><property name="commits" value="1" /></properties>' if commits else "")
        + "</testcase>"
        for classname, name, seconds, commits in cases
    )
    path = folder / "report.xml"
    path.write_text(f"<testsuites><testsuite>{rows}</testsuite></testsuites>")
    return [path]


def test_a_runs_reports_give_each_tests_seconds_and_whether_it_commits(tmp_path: Path) -> None:
    reports = _reports(
        tmp_path,
        [("tests.test_a", "test_chat", 6.5, True), ("tests.test_a.TestB", "test_x[1]", 0.1, False)],
    )

    assert timings_of_reports(reports) == {
        "tests.test_a::test_chat": Timed(6.5, True),
        "tests.test_a.TestB::test_x[1]": Timed(0.1, False),
    }


def test_the_tests_main_does_not_have_are_the_added_ones_slowest_first() -> None:
    pr = {"old": Timed(9.0, True), "new_fast": Timed(0.2, False), "new_chat": Timed(6.0, True)}

    assert added_tests(pr, {"old", "gone_from_pr"}) == [
        ("new_chat", Timed(6.0, True)),
        ("new_fast", Timed(0.2, False)),
    ]


def test_only_tests_in_files_the_pr_changed_count_as_added() -> None:
    # Main's newest green run can lag behind main: tests other PRs just merged aren't this PR's.
    pr = {
        "tests.test_mine::test_new": Timed(6.0, True),
        "tests.test_mine.TestBox::test_new": Timed(1.0, False),
        "tests.test_merged_elsewhere::test_new": Timed(9.0, True),
    }
    changed = modules_of_changed_files(["backend/tests/test_mine.py", "frontend/src/App.tsx"])

    assert added_tests(pr, set(), changed) == [
        ("tests.test_mine::test_new", Timed(6.0, True)),
        ("tests.test_mine.TestBox::test_new", Timed(1.0, False)),
    ]


def test_a_comment_is_worth_it_for_a_minute_added_or_one_test_over_20_seconds() -> None:
    under_a_minute = [(name, Timed(15.0, True)) for name in "abcd"]
    assert not worth_a_comment(under_a_minute[:3] + [("d", Timed(14.0, True))])
    assert worth_a_comment(under_a_minute)
    assert worth_a_comment([("a", Timed(21.0, True))])
    assert not worth_a_comment([])


def test_the_report_gives_the_total_the_counts_and_the_slowest_five() -> None:
    added = [(f"tests.test_a::test_{n}", Timed(float(n), n > 2)) for n in range(7, 0, -1)]

    text = report(added)

    assert (
        "**28.0 test-seconds** added by **7 new tests**, 5 of them commit to the database" in text
    )
    assert "| 7.0 s | yes | `tests.test_a::test_7` |" in text
    assert "`tests.test_a::test_3`" in text
    assert "`tests.test_a::test_2`" not in text


def test_the_report_says_so_when_no_test_was_added() -> None:
    assert "No new tests" in report([])
