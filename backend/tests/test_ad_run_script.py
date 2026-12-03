"""Run the batch command with a fake VM API and backend shell."""

import io
import json
import runpy
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ad-runs/run.py"


def test_the_run_records_which_agent_received_each_first_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    links = [
        {
            "key": "one",
            "url": "https://shop.test/one",
            "message": "https://shop.test/one\nShow how it folds.",
        },
        {"key": "two", "url": "https://shop.test/two"},
    ]
    (tmp_path / "links.json").write_text(json.dumps(links))
    sessions: list[str] = []
    sent: dict[str, str] = {}
    approved: dict[str, dict[str, Any]] = {}
    read_calls = 0

    def api(request: urllib.request.Request, *, timeout: int) -> io.BytesIO:
        nonlocal read_calls
        path = request.selector.removeprefix("/api/sessions/").strip("/")
        payload = request.data
        assert payload is None or isinstance(payload, bytes)
        data = json.loads(payload) if payload is not None else None
        method = request.get_method()
        if not path and method == "POST":
            ident = str(len(sessions) + 1)
            sessions.append(ident)
            return io.BytesIO(json.dumps({"id": ident}).encode())
        if not path and method == "GET":
            read_calls += 1
            if read_calls > 8:
                pytest.fail("The command waited instead of finishing both ads")
            return io.BytesIO(json.dumps([{"id": ident} for ident in sessions]).encode())
        ident, _, operation = path.partition("/")
        assert ident in sessions
        if operation == "messages" and method == "POST":
            assert isinstance(data, dict)
            sent[ident] = data["text"]
        elif operation == "messages" and method == "GET":
            plan = {"title": "A small everyday fix"}
            card = {"id": 1, "state": "open", "questions": [{"key": "plan", "choices": [plan]}]}
            card["buy"] = "Packs flat"
            return io.BytesIO(json.dumps([{"plan_card": card}]).encode())
        elif operation == "plan-cards/1/answer" and method == "POST":
            assert isinstance(data, dict)
            approved[ident] = data
        elif not operation and method == "GET":
            return io.BytesIO(b'{"name":"Comparison fake-name"}')
        else:
            pytest.fail(f"Unexpected API call {method} {path}")
        return io.BytesIO(b"{}")

    def shell(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        code = command[-1]
        output = ""
        if "DONEID" in code:
            output = "".join(f"DONEID {ident}\n" for ident in approved)
        elif "SPENT" in code:
            output = "SPENT 0\n"
        else:
            assert any(
                name in code for name in ("ad_run_problems", "setup_refusals_since", "print('AD'")
            )
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(
        sys,
        "argv",
        [str(SCRIPT), str(tmp_path), "--name", "Comparison", "--pause-at", "20"],
    )
    monkeypatch.setattr(time, "sleep", lambda _: None)
    monkeypatch.setattr(urllib.request, "urlopen", api)
    monkeypatch.setattr(subprocess, "run", shell)
    runpy.run_path(str(SCRIPT), run_name="__main__")

    assert sent == {"1": links[0]["message"], "2": links[1]["url"]}
    assert approved == {"1": {"use_picks": True}, "2": {"use_picks": True}}
    assert json.loads((tmp_path / "ads.json").read_text()) == {"one": "1", "two": "2"}
    assert json.loads((tmp_path / "run.json").read_text())["agent_paths"] == {
        "one": "one_agent",
        "two": "one_agent",
    }

    # An interruption after recording ads.json can leave a session's path missing.
    run_path = tmp_path / "run.json"
    run = json.loads(run_path.read_text())
    del run["agent_paths"]["two"]
    run_path.write_text(json.dumps(run))
    read_calls = 0
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert sessions == ["1", "2"]
    assert sent == {"1": links[0]["message"], "2": links[1]["url"]}
    assert json.loads((tmp_path / "run.json").read_text())["agent_paths"] == {
        "one": "one_agent",
        "two": "one_agent",
    }

    # A pre-cutover run can lack a path entry while its known historical path stays intact.
    run = json.loads(run_path.read_text())
    run.pop("new_chat_path")
    run["agent_paths"] = {"one": "legacy"}
    run_path.write_text(json.dumps(run))
    read_calls = 0
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert json.loads(run_path.read_text())["agent_paths"] == {"one": "legacy", "two": "unknown"}
