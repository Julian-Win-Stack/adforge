"""Start a test chat with its answerer, and answer the agent, with the box's API and shell faked."""

import io
import json
import runpy
import subprocess
import sys
import time
import urllib.error
import urllib.request
from email.message import Message as Headers
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts/ad-runs"


class Reply(io.BytesIO):
    def __init__(self, body: Any = None, headers: dict[str, str] | None = None) -> None:
        super().__init__(json.dumps(body).encode() if body is not None else b"")
        self.headers = Headers()
        for name, value in (headers or {}).items():
            self.headers[name] = value


def refused(request: urllib.request.Request, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(request.full_url, code, "no", Headers(), io.BytesIO(b"{}"))


def body_of(request: urllib.request.Request) -> Any:
    data = request.data
    assert data is None or isinstance(data, bytes)
    return json.loads(data) if data else None


# --- start_chat.py ---------------------------------------------------------------------------


CHAT_ID = "abcdef12-0000-0000-0000-000000000000"
FIRST = ["--name", "Tiny 2", "--owner", "j@shop.test", "--message", "https://shop.test/cross"]


class Box:
    """The fake box start_chat.py runs on: its API, backend shell and systemd."""

    def __init__(self) -> None:
        self.steps: list[str] = []
        self.unit_state = "active"
        self.api_down = False
        self.owner = "7"
        self.first_message_refused = False

    def api(self, request: urllib.request.Request, *, timeout: int) -> Reply:
        path, method = request.selector, request.get_method()
        assert request.get_header("Authorization") == "Bearer key"
        if self.api_down:
            raise urllib.error.URLError("connection refused")
        if path == "/api/sessions/" and method == "GET":
            return Reply([])
        if path == "/api/sessions/" and method == "POST":
            self.steps.append("chat made")
            return Reply({"id": CHAT_ID})
        if path.endswith("/messages/") and method == "POST":
            if self.first_message_refused:
                raise refused(request, 409)
            self.steps.append(f"first message: {body_of(request)['text']}")
            return Reply({})
        pytest.fail(f"Unexpected API call {method} {path}")

    def run(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "docker":
            code = command[-1]
            if "OWNER" in code:
                self.steps.append("owner looked up")
                return subprocess.CompletedProcess(command, 0, f"OWNER {self.owner}\n", "")
            self.steps.append(f"chat updated: {code.splitlines()[-1]}")
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[0] == "systemd-run":
            self.steps.append(f"answerer started: {command[1]} {command[-1]}")
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[:2] == ["systemctl", "is-active"]:
            return subprocess.CompletedProcess(command, 0, self.unit_state + "\n", "")
        self.steps.append(" ".join(command))
        return subprocess.CompletedProcess(command, 0, "", "")


def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, box: Box, *args: str) -> None:
    """Run start_chat.py on `box`, with FIRST unless `args` are given."""
    monkeypatch.setenv("ADFORGE_MACHINE_KEY", "key")
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(time, "sleep", lambda _: None)
    monkeypatch.setattr(urllib.request, "urlopen", box.api)
    monkeypatch.setattr(subprocess, "run", box.run)
    monkeypatch.setattr(sys, "path", [*sys.path])
    script = runpy.run_path(str(SCRIPTS / "start_chat.py"), run_name="start_chat")
    script["main"]([str(tmp_path), *(args or FIRST)])


def test_a_test_chat_starts_under_its_owner_with_the_answerer_running_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box()
    start(tmp_path, monkeypatch, box)

    assert box.steps == [
        "owner looked up",
        "chat made",
        f"chat updated: Session.objects.filter(pk='{CHAT_ID}').update(owner_id=7, name='Tiny 2')",
        f"answerer started: --unit=adforge-answer-abcdef12 {tmp_path}",
        "first message: https://shop.test/cross",
    ]
    chat = json.loads((tmp_path / "chat.json").read_text())
    assert chat["session"] == CHAT_ID and chat["owner"] == 7 and chat["started"]
    assert json.loads((tmp_path / "answers.json").read_text())["card"] == {"ideas": [0, 1, 2]}


def test_a_card_answer_at_the_top_of_the_sheet_is_the_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sheet = tmp_path / "sheet.json"
    sheet.write_text(json.dumps({"use_picks": True, "say": "Your call."}))
    start(tmp_path / "run", monkeypatch, Box(), *FIRST, "--answers", str(sheet))

    written = json.loads((tmp_path / "run" / "answers.json").read_text())
    assert written["card"] == {"use_picks": True} and written["say"] == "Your call."


def test_no_first_message_is_sent_when_the_answerer_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    box = Box()
    box.unit_state = "failed"
    with pytest.raises(SystemExit) as stopped:
        start(tmp_path, monkeypatch, box)

    assert stopped.value.code == 1
    assert not [step for step in box.steps if step.startswith("first message")]
    assert "the answerer did not start" in capsys.readouterr().out


def test_a_refused_first_message_stops_the_answerer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Box()
    box.first_message_refused = True
    with pytest.raises(SystemExit):
        start(tmp_path, monkeypatch, box)

    assert box.steps[-1] == "systemctl stop adforge-answer-abcdef12"


@pytest.mark.parametrize(
    ("setup", "args", "why"),
    [
        (lambda box, run: None, ["--name", "T", "--message", " "], "the first message is empty"),
        (lambda box, run: setattr(box, "api_down", True), FIRST, "is not answering"),
        (lambda box, run: setattr(box, "owner", "NONE"), FIRST, "no account 'j@shop.test'"),
        (lambda box, run: (run / "chat.json").write_text("{}"), FIRST, "already holds a chat"),
    ],
)
def test_start_chat_makes_nothing_when_it_cannot_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: Any,
    args: list[str],
    why: str,
) -> None:
    box = Box()
    setup(box, tmp_path)
    with pytest.raises(SystemExit) as stopped:
        start(tmp_path, monkeypatch, box, *args)

    assert stopped.value.code == 1
    assert why in capsys.readouterr().out
    assert "chat made" not in box.steps


# --- answerer.py -----------------------------------------------------------------------------


class Chat:
    """The fake app the answerer polls: its messages, headers and what it was sent."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {"X-Waiting-On-Owner": "false"}
        self.sent: list[Any] = []
        self.refuse_ideas = False
        self.down = False
        self.finished = "ADS 3 1\n"
        self.asks = "ASKS 0 0\n"
        self.card_failure: Exception | None = None
        self.gone = False

    def api(self, request: urllib.request.Request, *, timeout: int) -> Reply:
        path, method = request.selector, request.get_method()
        if self.down:
            raise urllib.error.URLError("connection refused")
        if self.gone:
            raise refused(request, 404)
        if path.endswith("/messages/") and method == "GET":
            return Reply(self.messages, self.headers)
        if "/plan-cards/" in path:
            body = body_of(request)
            if self.card_failure is not None:
                raise self.card_failure
            if self.refuse_ideas and "ideas" in body:
                raise refused(request, 400)
            self.sent.append(("card", body))
            card_id = int(path.split("/plan-cards/")[1].split("/")[0])
            self.messages.append(
                {"seq": len(self.messages) + 1, "role": "user", "answers_plan_card": card_id}
            )
            return Reply({})
        if path.endswith("/messages/") and method == "POST":
            self.sent.append(("text", body_of(request)["text"]))
            self.messages.append({"seq": len(self.messages) + 1, "role": "user", "text": "x"})
            return Reply({})
        pytest.fail(f"Unexpected API call {method} {path}")

    def shell(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        output = self.asks if "ASKS" in command[-1] else self.finished
        return subprocess.CompletedProcess(command, 0, output, "")

    def agent_says(self, text: str, card: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"seq": len(self.messages) + 1, "role": "agent", "text": text}
        if card:
            message["plan_card"] = card
        self.messages.append(message)


def answerer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chat: Chat, clock: list[float]
) -> Any:
    if not (tmp_path / "chat.json").exists():
        (tmp_path / "chat.json").write_text(json.dumps({"session": "s1", "name": "Tiny 2"}))
    monkeypatch.setattr(urllib.request, "urlopen", chat.api)
    monkeypatch.setattr(subprocess, "run", chat.shell)
    script = runpy.run_path(str(SCRIPTS / "answerer.py"), run_name="answerer")
    return script["Answerer"](str(tmp_path), clock=lambda: clock[0])


def ideas_card(card_id: int, choices: int) -> dict[str, Any]:
    plans = [{"title": f"Idea {n}"} for n in range(choices)]
    return {"id": card_id, "state": "open", "questions": [{"key": "plan", "choices": plans}]}


def test_the_answerer_answers_every_open_card_from_the_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, clock = Chat(), [0.0]
    bot = answerer(tmp_path, monkeypatch, chat, clock)

    chat.agent_says("Here are your ideas", ideas_card(1, 3))
    bot.poll()
    bot.poll()  # an answered card isn't answered twice
    chat.agent_says("Only two this time", ideas_card(2, 2))
    bot.poll()
    chat.refuse_ideas = True
    chat.agent_says("A card that takes one plan", ideas_card(3, 3))
    bot.poll()

    assert chat.sent == [
        ("card", {"ideas": [0, 1, 2]}),
        ("card", {"ideas": [0, 1]}),
        ("card", {"use_picks": True}),
    ]
    log = (tmp_path / "owner-answers-live.log").read_text()
    assert "1. Idea 0; 2. Idea 1; 3. Idea 2" in log and '{"ideas": [0, 1, 2]}' in log


def test_the_answerer_answers_a_typed_question_after_the_chat_waits_30_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, clock = Chat(), [0.0]
    bot = answerer(tmp_path, monkeypatch, chat, clock)

    chat.agent_says("Should the cross be gold or silver?")
    bot.poll()  # still working: nothing to answer
    chat.headers["X-Waiting-On-Owner"] = "true"
    bot.poll()
    clock[0] = 29
    bot.poll()
    assert chat.sent == []
    chat.headers["X-Session-Paused"] = "true"
    clock[0] = 40
    bot.poll()  # the owner paused it: nobody answers
    assert chat.sent == []
    chat.headers["X-Session-Paused"] = "false"
    bot.poll()
    clock[0] = 80
    bot.poll()
    bot.poll()  # the owner spoke last: nothing more

    assert chat.sent == [("text", "Go with your own pick.")]
    log = (tmp_path / "owner-answers-live.log").read_text()
    assert "Q: Should the cross be gold or silver?\nA: Go with your own pick." in log


def test_the_answerer_stops_typing_after_the_sheets_most_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, clock = Chat(), [0.0]
    (tmp_path / "answers.json").write_text(json.dumps({"most_says": 2, "say": "Your call."}))
    bot = answerer(tmp_path, monkeypatch, chat, clock)
    chat.headers["X-Waiting-On-Owner"] = "true"

    for turn in range(4):
        chat.agent_says(f"Question {turn}?")
        bot.poll()
        clock[0] += 31
        bot.poll()

    assert chat.sent == [("text", "Your call."), ("text", "Your call.")]
    assert "STOP: sent 2 typed answers" in (tmp_path / "answerer.log").read_text()


def test_the_answerer_logs_failed_polls_and_ends_when_every_ad_is_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, clock = Chat(), [0.0]
    bot = answerer(tmp_path, monkeypatch, chat, clock)

    chat.down = True
    assert bot.poll() is True
    chat.down = False
    for _ in range(5):
        assert bot.poll() is True  # one ad of three still being made
    chat.finished = "ADS 3 0\n"
    for _ in range(5):
        assert bot.poll() is True
    assert bot.poll() is False

    log = (tmp_path / "answerer.log").read_text()
    assert "POLL FAILED: <urlopen error connection refused>" in log
    assert "DONE: every ad of the chat is finished" in log


def test_the_answerer_ends_after_its_hours(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chat, clock = Chat(), [0.0]
    bot = answerer(tmp_path, monkeypatch, chat, clock)

    clock[0] = 6 * 3600
    assert bot.poll() is False
    assert "STOP: answerer ran 6.0 hours" in (tmp_path / "answerer.log").read_text()


def test_the_answerer_retries_a_card_after_a_timeout_and_stops_at_most_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, clock = Chat(), [0.0]
    bot = answerer(tmp_path, monkeypatch, chat, clock)

    chat.card_failure = TimeoutError("timed out")
    chat.agent_says("Ideas", ideas_card(1, 3))
    bot.poll()
    chat.card_failure = None
    bot.poll()
    for card_id in range(2, 9):
        chat.agent_says("Ideas again", ideas_card(card_id, 3))
        bot.poll()

    assert len(chat.sent) == 6
    log = (tmp_path / "answerer.log").read_text()
    assert "CARD ANSWER FAILED card 1 {'ideas': [0, 1, 2]}: timed out" in log
    assert "STOP: plan card shown 7 times" in log


def test_a_restarted_answerer_keeps_its_counts_and_start_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, clock = Chat(), [0.0]
    (tmp_path / "answers.json").write_text(json.dumps({"most_says": 1}))
    bot = answerer(tmp_path, monkeypatch, chat, clock)
    chat.headers["X-Waiting-On-Owner"] = "true"
    chat.agent_says("Gold or silver?")
    bot.poll()
    clock[0] = 31
    bot.poll()

    again = answerer(tmp_path, monkeypatch, chat, clock)
    chat.agent_says("And the length?")
    again.poll()
    clock[0] = 70
    again.poll()

    assert chat.sent == [("text", "Go with your own pick.")]
    chat_file = tmp_path / "chat.json"
    chat_file.write_text(json.dumps({"session": "s1", "started": "2026-12-11T10:00:00Z"}))
    late = answerer(tmp_path, monkeypatch, chat, [1796983200.0 + 6 * 3600])
    assert late.poll() is False


def test_the_answerer_does_not_type_when_the_chat_waits_for_a_pasted_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, clock = Chat(), [0.0]
    bot = answerer(tmp_path, monkeypatch, chat, clock)
    chat.asks = "ASKS 1 0\n"
    chat.headers["X-Waiting-On-Owner"] = "true"

    chat.agent_says("I couldn't read the page. Paste it in the panel?")
    bot.poll()
    clock[0] = 31
    bot.poll()
    bot.poll()

    assert chat.sent == []
    log = (tmp_path / "answerer.log").read_text()
    assert log.count("STOP: the chat waits for the product page pasted into its panel") == 1


def test_the_answerer_ends_when_the_chat_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, clock = Chat(), [0.0]
    bot = answerer(tmp_path, monkeypatch, chat, clock)

    chat.gone = True
    assert bot.poll() is False
    assert "STOP: the chat is gone" in (tmp_path / "answerer.log").read_text()
