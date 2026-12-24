"""The robot that plays a user during a deploy (scripts/deploy-check): what it counts as a
failure, against a fake machine."""

import importlib
import json
import re
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts/deploy-check"
sys.path.insert(0, str(SCRIPTS))
records: Any = importlib.import_module("record")
machines: Any = importlib.import_module("machine")
parts: Any = importlib.import_module("parts")
robot: Any = importlib.import_module("robot")

CHAT, OWN = "11111111-aaaa", "22222222-bbbb"


@pytest.fixture
def kept(tmp_path: Path) -> Any:
    about = {"machine": "http://localhost", "read_only": False, "parts": ["page", "upload"]}
    return records.Record(tmp_path / "run", about)


def at(server: HTTPServer, record: Any = None) -> Any:
    return machines.Machine(server.url_for("").rstrip("/"), "the-key", record)


class Rounds:
    """Stands in for the robot's stop: it stops after `rounds` waits, and never waits long."""

    def __init__(self, rounds: int) -> None:
        self.soon = self
        self.now = threading.Event()
        self.left = rounds

    def is_set(self) -> bool:
        return self.left <= 0

    def wait(self, seconds: float) -> bool:
        self.left -= 1
        return self.is_set()


# --- What a failure is -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "seconds", "error", "more", "why"),
    [
        (200, 4.9, "", {}, ""),
        (200, 5.1, "", {}, "took 5.1 s"),
        (200, 200.0, "", {"may_be_slow": True}, ""),
        (502, 0.1, "", {}, "answered 502"),
        (404, 0.1, "", {}, "answered 404"),
        (400, 0.1, "", {"expected": (400,)}, ""),
        (None, 0.1, "no answer", {}, "no answer"),
    ],
)
def test_a_request_fails_for_its_status_its_time_or_no_answer(
    status: int | None, seconds: float, error: str, more: dict[str, Any], why: str
) -> None:
    assert records.why_failed(status, seconds, error, **more) == why


def test_a_connection_that_closes_is_a_failure(kept: Any) -> None:
    closed = machines.Machine("http://127.0.0.1:1", "the-key", kept)

    assert closed.send("page", "GET", "/") is None

    result = kept.close()
    assert result["failures"] == 1
    assert "no answer (ConnectionRefusedError" in result["failed"][0]["why"]


def test_an_answer_cut_off_before_its_end_is_a_failure(kept: Any) -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:

        def half() -> None:
            caller, _ = server.accept()
            with caller:
                caller.recv(65536)
                caller.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nhalf")

        threading.Thread(target=half, daemon=True).start()
        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        assert machines.Machine(address, "the-key", kept).send("page", "GET", "/") is None

    assert "IncompleteRead" in kept.close()["failed"][0]["why"]


def test_a_viewer_stands_still_only_while_nothing_more_has_loaded() -> None:
    viewer = records.Playhead(0.0)
    assert viewer.loaded(4.0, 1.0) == 1.0  # one second before it began
    assert viewer.stood_still(3.0) == 0.0
    assert viewer.position == 2.0
    # It ran out at 5.0, and the next piece came at 12.0.
    assert viewer.loaded(8.0, 12.0) == 7.0
    assert viewer.position == 4.0


# --- Each part against a fake machine --------------------------------------------------------


def test_a_video_that_stops_for_long_is_a_failure_of_its_own(
    kept: Any, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parts, "LONGEST_STALL_SECONDS", 0.2)
    monkeypatch.setattr(parts, "VIDEO_PIECE_BYTES", 10)
    down_until = time.monotonic() + 0.5

    def piece(request: Request) -> Response:
        first, last = request.headers["Range"].removeprefix("bytes=").split("-")
        if first == "10" and time.monotonic() < down_until:
            return Response(status=502)
        length = int(last) - int(first) + 1
        headers = {"Content-Range": f"bytes {first}-{last}/20"}
        return Response(b"x" * length, 206, headers)

    httpserver.expect_request("/media/ad.mp4").respond_with_handler(piece)
    monkeypatch.setattr(parts, "TRY_AGAIN", 0.05)
    stopping = parts.Stopping()
    parts._play_once(
        at(httpserver, kept), kept, "media video", "/media/ad.mp4", 0.1, True, stopping
    )

    why = [line["why"] for line in kept.close()["failed"]]
    assert "answered 502" in why
    assert why[-1].startswith("the video stood still for 0.")


def test_a_video_answered_whole_instead_of_by_piece_is_a_failure(
    kept: Any, httpserver: HTTPServer
) -> None:
    httpserver.expect_request("/media/ad.mp4").respond_with_data(b"x" * 20)
    parts.video(at(httpserver, kept), kept, "media video", "/media/ad.mp4", 1, True, Rounds(1))
    assert kept.close()["failed"][0]["why"] == "answered 200"


def refusal(request: Request) -> Response:
    """The app's: it reads both files, then refuses each by name."""
    photo, video = request.files["photos"], request.files["videos"]
    assert len(video.read()) == 200_000
    said = {
        "photos": [f"{photo.filename} isn't an image."],
        "videos": [f"{video.filename} isn't a video."],
    }
    return Response(json.dumps(said), 400)


def upload(server: HTTPServer, record: Any, rounds: int = 1) -> dict[str, Any]:
    parts.upload(at(server, record), record, OWN, 0.2, 0.1, Rounds(rounds))
    result: dict[str, Any] = record.close()
    return result


def test_an_upload_is_whole_when_the_refusal_names_the_last_file_sent(
    kept: Any, httpserver: HTTPServer
) -> None:
    stopping = parts.Stopping()

    def once(request: Request) -> Response:
        stopping.ask()
        return refusal(request)

    httpserver.expect_request(f"/api/sessions/{OWN}/messages/").respond_with_handler(once)
    parts.upload(at(httpserver, kept), kept, OWN, 0.2, 0.1, stopping)

    result = kept.close()
    assert (result["uploads_whole"], result["failures"]) == (1, 0)


@pytest.mark.parametrize(
    ("status", "said"),
    [
        # Refused on the first file alone, or on something before the files: it says nothing
        # about the rest of the upload having arrived.
        (400, {"videos": ["deploy-check.bin isn't a video."]}),
        (400, {"detail": "Too large."}),
        (401, {"detail": "Sign in."}),
        (413, {}),
    ],
)
def test_an_upload_refused_before_its_end_is_a_failure(
    kept: Any, httpserver: HTTPServer, status: int, said: dict[str, Any]
) -> None:
    httpserver.expect_request(f"/api/sessions/{OWN}/messages/").respond_with_json(said, status)
    result = upload(httpserver, kept)
    assert (result["failures"], result["uploads_whole"]) == (1, 0)


def test_an_upload_the_app_kept_pauses_the_chat_and_is_the_last(
    kept: Any, httpserver: HTTPServer
) -> None:
    httpserver.expect_request(f"/api/sessions/{OWN}/messages/").respond_with_json({}, 201)
    httpserver.expect_request(f"/api/sessions/{OWN}/pause/", "POST").respond_with_json({})
    result = upload(httpserver, kept, rounds=5)
    assert [line["path"].split("/")[-2] for line in result["lines"] if "path" in line] == [
        "messages",
        "pause",
    ]
    assert result["failures"] == 1


def test_a_new_version_and_a_missing_page_file_are_seen(kept: Any, httpserver: HTTPServer) -> None:
    page = '<script src="/assets/new.js"></script>'
    httpserver.expect_request("/").respond_with_data(page, content_type="text/html")
    # The door gives the page for a file it doesn't have.
    httpserver.expect_request("/assets/new.js").respond_with_data(page, content_type="text/html")
    versions = iter(("one", "two"))
    httpserver.expect_request("/version.json").respond_with_handler(
        lambda _: Response(json.dumps({"version": next(versions)}))
    )
    parts.page(at(httpserver, kept), kept, Rounds(2))

    result = kept.close()
    assert [move["version"] for move in result["tab"]] == ["two"]
    assert {line["why"] for line in result["failed"]} == {"gave the page instead of the file"}


# --- Starting it -----------------------------------------------------------------------------


def machine_with(server: HTTPServer, owner: str | None) -> Any:
    video = {
        "position": 0,
        "finished_ad": True,
        "url": "/media/ad.mp4",
        "seconds": 15.0,
    }
    chat = {"owner_email": owner, "messages": [{"seq": 4, "attachments": [video]}]}
    people = {"people": [{"email": "Owner@Shop.test"}]}
    link = {"session": {"id": CHAT}, "stopped_at": None, "link": "https://x.test/watch/code"}
    server.expect_request(f"/api/sessions/{CHAT}/", "GET").respond_with_json(chat)
    server.expect_request("/api/activity/", "GET").respond_with_json(people)
    server.expect_request("/api/activity/links/", "GET").respond_with_json(
        {"shared_videos": [link]}
    )
    return at(server)


def test_a_shops_chat_is_refused(httpserver: HTTPServer) -> None:
    with pytest.raises(machines.Refused, match="a shop's"):
        robot.look_up(machine_with(httpserver, "owner@shop.test"), CHAT, read_only=False)


def test_read_only_finds_the_link_without_writing(httpserver: HTTPServer) -> None:
    # Any call but the GETs above would be answered 500, and the look-up refused.
    found = robot.look_up(machine_with(httpserver, "julian@staff.test"), CHAT, read_only=True)
    assert found == {"media": "/media/ad.mp4", "seconds": 15.0, "code": "code"}


@pytest.mark.parametrize(("read_only", "touching"), [(False, False), (True, False), (True, True)])
def test_what_a_run_writes(
    tmp_path: Path,
    httpserver: HTTPServer,
    monkeypatch: pytest.MonkeyPatch,
    read_only: bool,
    touching: bool,
) -> None:
    """Outside read-only: its own chat, that chat's note and upload, and the link. A touch only
    when asked. All of it with the real threads, stopped after a moment."""
    machine_with(httpserver, None)
    wrote: set[tuple[str, str]] = set()

    def write(request: Request) -> Response:
        wrote.add((request.method, request.path))
        said: dict[str, Any] = {"id": OWN, "link": "https://x.test/watch/code", "text": ""}
        if request.path.endswith("/messages/"):
            return Response("{}", 400)
        return Response(json.dumps(said), 201 if request.path == "/api/sessions/" else 200)

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        httpserver.expect_request(re.compile(".*"), method).respond_with_handler(write)
    monkeypatch.setattr(parts, "NOTE_EVERY", 0.05)
    given = [str(tmp_path / "run"), "--chat", CHAT, "--no-browser", "--upload-mb", "0.01"]
    given += ["--api", httpserver.url_for("/api"), "--upload-seconds", "0.01"]
    given += ["--read-only"] * read_only + ["--touch"] * touching
    stopping = parts.Stopping()
    threading.Timer(0.3, stopping.ask).start()
    result = robot.run(robot.options(given), "the-key", stopping)

    own = f"/api/sessions/{OWN}/"
    writes = {
        ("POST", "/api/sessions/"),
        ("PATCH", own),
        ("DELETE", own),
        ("PUT", f"{own}notes/"),
        ("POST", f"{own}messages/"),
        ("POST", f"/api/sessions/{CHAT}/messages/4/attachments/0/share/"),
    }
    assert wrote == (set() if read_only else writes) | (
        {("POST", "/api/touch/")} if touching else set()
    )
    assert "code" not in json.dumps(result).replace('"kind"', "")


@pytest.mark.parametrize("address", ["http://app.shop.test", "ftp://app.shop.test", "https://"])
def test_the_key_goes_only_over_https(address: str) -> None:
    with pytest.raises(machines.Refused):
        machines.address_of(address)


def test_the_address_may_end_in_api() -> None:
    assert machines.address_of("https://app.shop.test/api") == "https://app.shop.test"
    assert machines.address_of("app.shop.test") == "https://app.shop.test"


# --- The report ------------------------------------------------------------------------------


def test_the_report_tells_failures_marks_and_the_tabs_move(kept: Any, tmp_path: Path) -> None:
    kept.request("upload", "POST", "/api/sessions/x/messages/", 400, 180.0, may_be_slow=True)
    kept.request("page", "GET", "/", 200, 0.4)
    records.mark(tmp_path / "run", "deploy starts")
    kept.request("shared video", "GET", "/shared/secret/video.mp4", 502, 0.0, "answered 502")
    kept.note("new_version", "page", "two")
    kept.note("tab_reloaded", "chat tab", "the tab reloaded itself")
    result = kept.close()

    said = records.in_words(result)
    assert (result["requests"], result["failures"]) == (3, 1)
    assert result["slowest"]["path"] == "/"
    assert said.index("deploy starts") < said.index("shared video: GET /shared/.../video.mp4")
    assert "moved to it by itself 0 s later" in said
    assert "secret" not in (tmp_path / "run" / "result.json").read_text()


def test_a_part_that_never_ran_is_no_pass(kept: Any) -> None:
    kept.request("page", "GET", "/", 200, 0.4)
    result = kept.close()
    assert (result["failures"], result["not_checked"]) == (0, ["upload"])
    assert "NOT CHECKED, no request was made: upload" in records.in_words(result)


def test_two_runs_never_share_a_record(tmp_path: Path, httpserver: HTTPServer) -> None:
    (tmp_path / "record.jsonl").write_text("{}")
    machine_with(httpserver, None)
    given = [str(tmp_path), "--chat", CHAT, "--read-only", "--no-browser"]
    asked = robot.options([*given, "--api", httpserver.url_for("/api")])
    with pytest.raises(machines.Refused, match="holds a run already"):
        robot.run(asked, "the-key", parts.Stopping())


# --- The real browser ------------------------------------------------------------------------


def test_a_tab_sends_the_machine_only_reads_even_while_it_closes(
    kept: Any, httpserver: HTTPServer
) -> None:
    """A shared page's report of a play, made as the page closes, would email staff."""
    browsers: Any = importlib.import_module("browser")
    page = """<div id="root"></div><script>
      const tell = () => {
        fetch("/api/seen/", { method: "POST", body: "{}", keepalive: true });
        navigator.sendBeacon("/api/seen/", "{}");
      };
      tell();
      addEventListener("pagehide", tell);
      fetch("/api/news/");
    </script>"""
    asked: list[tuple[str, str]] = []

    def answer(request: Request) -> Response:
        asked.append((request.method, request.path))
        return Response(page, content_type="text/html")

    httpserver.expect_request(re.compile(".*")).respond_with_handler(answer)
    with browsers.sync_playwright() as playwright:
        browser = browsers.launch(playwright, at(httpserver))
        tab = browsers.Tab(browser, at(httpserver), kept, "video tab", "/watch/code")
        tab.open()
        assert tab.is_open()
        tab.page.wait_for_timeout(200)
        tab.close()
        browser.close()

    assert set(asked) - {("GET", "/favicon.ico")} == {("GET", "/watch/code"), ("GET", "/api/news/")}
    assert kept.close()["failures"] == 0
