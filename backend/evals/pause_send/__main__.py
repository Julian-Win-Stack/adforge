"""Run the Pause, mid-work message and Send now eval (ticket #1190): every case, five times,
through the chat, with paid steps faked and the Producer's text model real (`--yes`)."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from .cases import CASE_BAR, CASES, TOTAL_BAR, Evidence, meets_bar

# What one run of a case costs in Producer text, measured on Dec 5 2026 ($15.74 for 37 runs
# that also answered finished steps), with room for case 2b.
USD_PER_RUN = Decimal("0.40")
# The cases a run plays: case 2 plays 2b after it, in the same chat.
PLAYED = ("1", "2", "3", "4", "5", "6", "7", "8")


def played(case: str) -> str:
    return "2" if case == "2b" else case


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.pause_send", description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="folder for the recorded chats")
    parser.add_argument("--cases", nargs="+", choices=tuple(CASES), help="default: every case")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--parallel", type=int, default=1)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--yes", action="store_true", help="use the real Producer text model")
    modes.add_argument("--fake", action="store_true", help="check the chats with a fake Producer")
    modes.add_argument(
        "--rejudge",
        action="store_true",
        help="judge the saved runs again with today's judges, calling no model",
    )
    args = parser.parse_args()
    if args.repeats < 1 or args.parallel < 1:
        parser.error("--repeats and --parallel must be positive")
    judged = list(dict.fromkeys(args.cases or CASES))
    plays = list(dict.fromkeys(played(case) for case in judged))
    out = args.out.resolve()
    if args.rejudge:
        rejudge(out)
        summary = summarize(out, judged, args.repeats)
        (out / "results.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(report(summary))
        return 0
    trial = "real-text" if args.yes else "fake"
    pending = [
        (case, repeat)
        for case in plays
        for repeat in range(1, args.repeats + 1)
        if not _saved(out, case, repeat)
    ]
    for path in out.glob("sessions/*/record.json"):
        if json.loads(path.read_text())["trial"] != trial:
            parser.error("use separate output folders for fake and real-text runs")
    estimate = USD_PER_RUN * len(pending)
    ceiling = estimate * Decimal("1.5")
    print(
        f"{len(pending)} chats to play. Text-only estimate ${estimate:.2f}, "
        f"stop at ${ceiling:.2f}.",
        flush=True,
    )
    if not (args.yes or args.fake):
        print("Pass --yes to use the real Producer text model, or --fake to check the chats.")
        return 0
    if args.yes and not (
        os.environ.get("OPENAI_API_KEY")
        or os.environ.get("AZUREE_OPENAI_KEY")
        and os.environ.get("AZUREE_OPENAI_BASE_URL")
    ):
        parser.error("the configured OpenAI text route has no credentials")
    out.mkdir(parents=True, exist_ok=True)
    spent = _spent(out)
    result = 0
    if pending:
        # pytest-django creates a test-only database; the suffix keeps it apart from other runs.
        from evals.repeated_asks.runner import _database_url

        slug = re.sub(r"[^a-z0-9_]+", "_", out.name.lower())[:14]
        path_hash = hashlib.sha256(os.fsencode(out)).hexdigest()[:7]
        env = {
            **os.environ,
            "ADFORGE_PAUSE_SEND_CASES": " ".join(plays),
            "ADFORGE_PAUSE_SEND_REPEATS": str(args.repeats),
            "ADFORGE_PAUSE_SEND_OUT": str(out),
            "ADFORGE_PAUSE_SEND_REAL": str(int(args.yes)),
            "ADFORGE_PAUSE_SEND_CEILING": str(spent + ceiling),
            "DATABASE_URL": _database_url(f"pause_send_{slug}_{path_hash}"),
        }
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "--reuse-db",
            "tests/pause_send_play.py",
        ]
        if args.parallel > 1:
            command.extend(("-n", str(args.parallel), "--dist", "worksteal"))
        with (out / "pytest.log").open("a") as log:
            result = subprocess.run(
                command, env=env, stdout=log, stderr=subprocess.STDOUT, check=False
            ).returncode
    summary = summarize(out, judged, args.repeats)
    (out / "results.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(report(summary))
    return result if summary["errors"] else 0


def rejudge(out: Path) -> None:
    """Judge every saved run again from its record; a run that errored stays an error."""
    for path in out.glob("sessions/*/record.json"):
        saved = json.loads(path.read_text())
        if saved["status"] == "error":
            continue
        evidence = Evidence(
            saved["owner"], saved["tool_calls"], saved["replies"], saved.get("facts", {})
        )
        failure = CASES[saved["case"]].judge(evidence)
        saved.update(status="fail" if failure else "pass", failure=failure)
        path.write_text(json.dumps(saved, indent=1, default=str))


def _saved(out: Path, case: str, repeat: int) -> bool:
    cases = ("2", "2b") if case == "2" else (case,)
    paths = [out / "sessions" / f"{each}--{repeat}" / "record.json" for each in cases]
    return all(p.is_file() and json.loads(p.read_text())["status"] != "error" for p in paths)


def _spent(out: Path) -> Decimal:
    return sum(
        (
            Decimal(json.loads(path.read_text())["producer_usd"])
            for path in out.glob("sessions/*/record.json")
        ),
        Decimal(0),
    )


def summarize(out: Path, judged: list[str], repeats: int) -> dict[str, object]:
    """Pass counts per case from the saved records. A run not saved, or saved as an error,
    is counted apart and never as a pass."""
    cases = []
    for case in judged:
        records = [
            json.loads(path.read_text())
            for repeat in range(1, repeats + 1)
            if (path := out / "sessions" / f"{case}--{repeat}" / "record.json").is_file()
        ]
        cases.append(
            {
                "case": case,
                "title": CASES[case].title,
                "runs": repeats,
                "passed": sum(r["status"] == "pass" for r in records),
                "failed": sum(r["status"] == "fail" for r in records),
                "errors": sum(r["status"] == "error" for r in records),
                "not_run": repeats - len(records),
                "failures": [
                    {"repeat": r["repeat"], "why": r["failure"]}
                    for r in records
                    if r["status"] != "pass"
                ],
            }
        )
    passed = {row["case"]: int(row["passed"]) for row in cases}
    return {
        "cases": cases,
        "passed": sum(passed.values()),
        "runs": repeats * len(judged),
        "errors": sum(int(row["errors"]) + int(row["not_run"]) for row in cases),
        "meets_bar": len(judged) == len(CASES) and meets_bar(passed, repeats),
        "bar": f"each case {CASE_BAR} of 5, all cases {TOTAL_BAR} of 45",
        "producer_usd": str(_spent(out)),
    }


def report(summary: dict[str, object]) -> str:
    lines = []
    for row in summary["cases"]:  # type: ignore[attr-defined]
        extra = ""
        if row["errors"] or row["not_run"]:
            extra = f" ({row['errors']} errors, {row['not_run']} not run)"
        lines.append(f"Case {row['case']:>2}: {row['passed']}/{row['runs']}{extra}  {row['title']}")
        for failure in row["failures"]:
            lines.append(f"    run {failure['repeat']}: {failure['why']}")
    lines.append(
        f"{summary['passed']}/{summary['runs']} runs passed. Bar ({summary['bar']}): "
        f"{'met' if summary['meets_bar'] else 'not met'}. Producer cost ${summary['producer_usd']}."
    )
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
