"""Run prepared one-agent test chats with an explicit text-only opt in."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

from .cases import CASES


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.one_agent", description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="folder for the recorded chats")
    parser.add_argument("--cases", nargs="+", choices=tuple(CASES), help="default: every case")
    parser.add_argument("--parallel", type=int, default=1)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--yes", action="store_true", help="use the real Producer text model")
    modes.add_argument(
        "--prepare", action="store_true", help="check all selected setups using fakes"
    )
    modes.add_argument("--fake", action="store_true", help="check record writing using fakes")
    args = parser.parse_args()
    if args.parallel < 1:
        parser.error("--parallel must be positive")
    if args.yes and args.parallel != 1:
        parser.error("real-text cases run one at a time so the cost limit is shared")
    available = [id_ for id_, case in CASES.items() if case.uses_text or not args.yes]
    if args.yes and args.cases and any(id_ not in available for id_ in args.cases):
        parser.error("Use --prepare or --fake for app-only controls.")
    requested = list(dict.fromkeys(args.cases or available))
    out = args.out.resolve()
    trial = "real-text" if args.yes else "fake"
    pending = []
    for case in requested:
        record = out / "sessions" / f"{case}--1" / "record.json"
        if args.prepare or not record.is_file():
            pending.append(case)
            continue
        saved = json.loads(record.read_text())
        if saved["trial"] != trial:
            parser.error("use separate output folders for fake and real-text runs")
        if saved["status"] == "error":
            # A provider error graded nothing, so the case runs again.
            pending.append(case)
    estimate = Decimal("0.20") * len(pending)
    ceiling = estimate * Decimal("1.5")
    print(
        f"{len(pending)} prepared chats. Text-only estimate ${estimate:.2f}, "
        f"stop at ${ceiling:.2f}.",
        flush=True,
    )
    if not (args.yes or args.prepare or args.fake):
        print("Pass --yes to start the text eval, or --prepare to check the setups with fakes.")
        return 0
    if args.yes and not (
        os.environ.get("OPENAI_API_KEY")
        or os.environ.get("AZUREE_OPENAI_KEY")
        and os.environ.get("AZUREE_OPENAI_BASE_URL")
    ):
        parser.error("the configured OpenAI text route has no credentials")
    out.mkdir(parents=True, exist_ok=True)
    baseline = sum(
        (
            Decimal(json.loads(path.read_text())["producer_usd"])
            for path in out.glob("sessions/*/record.json")
        ),
        Decimal(0),
    )
    result = 0
    if pending:
        # pytest-django creates a test-only database. The suffix keeps it separate from other runs.
        from evals.repeated_asks.runner import _database_url

        slug = re.sub(r"[^a-z0-9_]+", "_", out.name.lower())[:14]
        path_hash = hashlib.sha256(os.fsencode(out)).hexdigest()[:7]
        name = f"one_agent_eval_{slug}_{path_hash}"
        env = {
            **os.environ,
            "ADFORGE_ONE_AGENT_EVAL_CASES": " ".join(pending),
            "ADFORGE_ONE_AGENT_EVAL_OUT": str(out),
            "ADFORGE_ONE_AGENT_EVAL_REAL": str(int(args.yes)),
            "ADFORGE_ONE_AGENT_EVAL_PREPARE": str(int(args.prepare)),
            "ADFORGE_ONE_AGENT_EVAL_CEILING": str(baseline + ceiling),
            "DATABASE_URL": _database_url(name),
        }
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "--reuse-db",
            "tests/one_agent_eval_play.py",
        ]
        if args.parallel > 1:
            command.extend(("-n", str(args.parallel), "--dist", "worksteal"))
        with (out / "pytest.log").open("a") as log:
            result = subprocess.run(
                command, env=env, stdout=log, stderr=subprocess.STDOUT, check=False
            ).returncode
    if args.prepare:
        print(f"Preparation details in {out / 'pytest.log'}")
        return result

    records = [
        json.loads(path.read_text())
        for case in requested
        if (path := out / "sessions" / f"{case}--1" / "record.json").is_file()
    ]
    counts = Counter(record["status"] for record in records)
    comparison = {
        record["case"]: record
        for record in records
        if record["case"] in {"product-music", "talking-music"} and record["status"] == "pass"
    }
    if len(comparison) == 2:
        product_level = comparison["product-music"]["after"]["music_mix"]["alone"]
        talking_level = comparison["talking-music"]["after"]["music_mix"]["under_voice"]
        if (
            product_level <= talking_level
            or comparison["product-music"]["after"]["music_mix"]
            == comparison["talking-music"]["after"]["music_mix"]
        ):
            comparison["product-music"].update(
                status="fail",
                failure=(
                    "The Producer did not choose distinct levels for product footage and speech."
                ),
            )
            path = out / "sessions" / "product-music--1" / "record.json"
            updated = path.with_suffix(".tmp")
            updated.write_text(json.dumps(comparison["product-music"], indent=2) + "\n")
            updated.replace(path)
            counts.update({"fail": 1, "pass": -1})
    missing = len(requested) - len(records)
    cost = sum((Decimal(record["producer_usd"]) for record in records), Decimal(0))
    summary = {
        "pass": counts["pass"],
        "fail": counts["fail"],
        "error": counts["error"],
        "missing": missing,
        "producer_usd": str(cost),
        "cases": [
            {key: record[key] for key in ("case", "status", "failure")} for record in records
        ],
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(
        f"{counts['pass']} passed, {counts['fail']} failed, {counts['error']} errors, "
        f"{missing} missing. Producer cost ${cost:.2f}."
    )
    for record in records:
        if record["status"] != "pass":
            reason = record["failure"] or "See the saved record."
            print(f"{record['case']} — {record['status']}: {reason}")
    return result or int(bool(counts["error"] or missing))


if __name__ == "__main__":
    sys.exit(main())
