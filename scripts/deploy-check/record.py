"""What counts as a failure during a deploy, and the record the robot keeps of its requests."""

import json
import re
import threading
import time
from collections import Counter
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# A person notices a request slower than this, or a video that stands still for longer.
SLOWEST_SECONDS = 5.0
LONGEST_STALL_SECONDS = 5.0

RECORD = "record.jsonl"
RESULT = "result.json"
# A shared link's code opens its video to anyone, so it is never written down.
_LINK_CODE = re.compile(r"(/(?:shared|watch)/)[^/?]+")


def why_failed(
    status: int | None,
    seconds: float,
    error: str = "",
    *,
    expected: Collection[int] = (200,),
    may_be_slow: bool = False,
) -> str:
    """Why one request is a failure, in words, or blank when it went as it should."""
    if error:
        return error
    if status not in expected:
        return f"answered {status}"
    if seconds > SLOWEST_SECONDS and not may_be_slow:
        return f"took {seconds:.1f} s"
    return ""


class Playhead:
    """Where a viewer is in a video that plays while it loads, and how long it has stood
    still waiting for more."""

    def __init__(self, now: float) -> None:
        self.position = 0.0
        self._loaded = 0.0
        self._at = now
        self._still_since: float | None = now

    def loaded(self, seconds: float, now: float) -> float:
        """The video has loaded up to `seconds`. Gives how long it had stood still until now."""
        stood = self.stood_still(now)
        self._loaded = max(self._loaded, seconds)
        if self._loaded > self.position:
            self._still_since = None
        return stood

    def stood_still(self, now: float) -> float:
        passed, left = now - self._at, self._loaded - self.position
        if passed > left and self._still_since is None:
            self._still_since = self._at + left
        self.position += min(passed, left)
        self._at = now
        return 0.0 if self._still_since is None else now - self._still_since


class Record:
    """Everything the robot did, written line by line to `<folder>/record.jsonl` as it happens,
    so a robot that is killed still leaves its record. Safe to use from every thread."""

    def __init__(self, folder: Path, about: dict[str, Any]) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self._lock = threading.Lock()
        # "x": two robots, or two runs, never share a record. "a": `mark` writes in it too.
        (folder / RECORD).open("x").close()
        self._file = (folder / RECORD).open("a", encoding="utf-8")
        self._write({"kind": "start", **about})

    def _write(self, line: dict[str, Any], at: float | None = None) -> None:
        with self._lock:
            self._file.write(_line(line, time.time() if at is None else at))
            self._file.flush()

    def request(
        self,
        part: str,
        method: str,
        path: str,
        status: int | None,
        seconds: float,
        why: str = "",
        *,
        may_be_slow: bool = False,
    ) -> None:
        """One request, begun `seconds` ago. `why` says why it is a failure."""
        path = _hidden(path)
        line = {"part": part, "method": method, "path": path, "status": status}
        if may_be_slow:
            line["may_be_slow"] = True
        self._write(
            {"kind": "request", **line, "seconds": round(seconds, 3), "why": why},
            time.time() - seconds,
        )
        if why:
            _say(f"FAILED {part}: {method} {path} {why}")

    def failed(self, part: str, why: str) -> None:
        """A failure that is no single request's, such as a video that stood still."""
        why = _hidden(why)
        self._write({"kind": "failure", "part": part, "why": why})
        _say(f"FAILED {part}: {why}")

    def note(self, kind: str, part: str, text: str) -> None:
        """Something worth knowing that is not a failure."""
        text = _hidden(text)
        self._write({"kind": kind, "part": part, "text": text})
        _say(f"{part}, {kind.replace('_', ' ')}: {text}")

    def close(self) -> dict[str, Any]:
        """Writes `<folder>/result.json` and gives it."""
        self._write({"kind": "end"})
        self._file.close()
        result = summary(read(self.folder))
        (self.folder / RESULT).write_text(json.dumps(result, indent=1), encoding="utf-8")
        return result


def _hidden(text: str) -> str:
    return _LINK_CODE.sub(r"\1...", text)


def _say(text: str) -> None:
    print(f"{datetime.now(UTC):%H:%M:%S} {text}", flush=True)


def _line(line: dict[str, Any], at: float) -> str:
    return json.dumps({"at": round(at, 3), **line}) + "\n"


def mark(folder: Path, text: str) -> None:
    """Writes `text` among a running robot's requests, from another terminal."""
    if not (folder / RECORD).exists():
        raise FileNotFoundError(f"No robot keeps its record in {folder}.")
    with (folder / RECORD).open("a", encoding="utf-8") as file:
        file.write(_line({"kind": "mark", "text": text}, time.time()))


def read(folder: Path) -> list[dict[str, Any]]:
    lines = (folder / RECORD).read_text(encoding="utf-8").splitlines()
    return sorted((json.loads(line) for line in lines), key=lambda line: line["at"])


def summary(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """The whole run: the counts, the slowest request, each failure, and every line."""
    about = next(line for line in lines if line["kind"] == "start")
    requests = [line for line in lines if line["kind"] == "request"]
    failures = [line for line in lines if line.get("why")]
    did = Counter(line["part"] for line in requests)
    timed = [line for line in requests if not line.get("may_be_slow")]
    return {
        "machine": about["machine"],
        "read_only": about["read_only"],
        "started": about["at"],
        "ended": lines[-1]["at"],
        "requests": len(requests),
        "failures": len(failures),
        "slowest": max(timed, key=lambda line: line["seconds"], default=None),
        "requests_by_part": {part: did[part] for part in about["parts"]},
        # A part that never made a request proves nothing, so the run can't pass without it.
        "not_checked": [part for part in about["parts"] if not did[part]],
        "uploads_whole": sum(line["kind"] == "upload_whole" for line in lines),
        "tab": tab_moves(lines),
        "failed": failures,
        "lines": lines,
    }


def tab_moves(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each new version the machine began to serve, and how many seconds later the open chat
    tab reloaded itself for it (None: not by the end of the run)."""
    loads = [line["at"] for line in lines if line["kind"] == "tab_reloaded"]
    return [
        {
            "version": line["text"],
            "at": line["at"],
            "after": next((round(load - line["at"]) for load in loads if load >= line["at"]), None),
        }
        for line in lines
        if line["kind"] == "new_version"
    ]


def in_words(result: dict[str, Any]) -> str:
    """The end report: what a person reads."""

    def clock(at: float) -> str:
        return datetime.fromtimestamp(at, UTC).strftime("%H:%M:%S")

    minutes = (result["ended"] - result["started"]) / 60
    said = [
        "",
        f"{result['requests']} requests in {minutes:.1f} minutes (times are UTC)",
        f"FAILURES: {result['failures']}",
    ]
    if slowest := result["slowest"]:
        said.append(
            f"Slowest: {slowest['seconds']:.1f} s, {slowest['part']} "
            f"{slowest['path']} at {clock(slowest['at'])}"
        )
    counts = ", ".join(f"{part} {count}" for part, count in result["requests_by_part"].items())
    said.append(f"Requests by part: {counts}")
    if "upload" in result["requests_by_part"]:
        said.append(f"Uploads that arrived whole: {result['uploads_whole']}")
    for move in result["tab"]:
        moved = f"moved to it by itself {move['after']} s later"
        still = "had not moved to it when the robot stopped (a tab asks every 5 minutes)"
        said.append(
            f"New version served at {clock(move['at'])}; the open chat tab "
            + (still if move["after"] is None else moved)
        )
    if result["not_checked"]:
        said.append(f"NOT CHECKED, no request was made: {', '.join(result['not_checked'])}")
    for line in result["lines"]:
        if line["kind"] == "mark":
            said.append(f"  {clock(line['at'])} ---- {line['text']}")
        elif line["kind"] == "console":
            said.append(f"  {clock(line['at'])} (console, not counted) {line['text']}")
        elif line.get("why"):
            asked = f"{line['method']} {line['path']} " if line["kind"] == "request" else ""
            # Listed by when it began, which for a cut upload can be minutes before.
            long = line.get("seconds", 0) > SLOWEST_SECONDS
            ended = f" (ended {clock(line['at'] + line['seconds'])})" if long else ""
            said.append(f"  {clock(line['at'])} {line['part']}: {asked}{line['why']}{ended}")
    return "\n".join(said)
