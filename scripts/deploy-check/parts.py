"""What the robot does over plain HTTP, each part on a thread of its own: the page, a chat,
the staff note, two videos, a slow upload and, when asked, a touch."""

import re
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

from machine import Answer, Machine, Refused
from record import LONGEST_STALL_SECONDS, Playhead, Record

PAGE_EVERY = 1.0
# As often as the chat page asks (frontend/src/Chat.tsx, POLL_EVERY_MS).
POLL_EVERY = 2.0
NOTE_EVERY = 3.0
# As often as a page in use tells of it (frontend/src/lastTouch.ts, EVERY_MS).
TOUCH_EVERY = 20.0
# After a failed piece of a video or upload, how soon it is tried again, as a player does.
TRY_AGAIN = 0.5
VIDEO_PIECE_BYTES = 256 * 1024
# How far ahead of the viewer a video loads: little, so that requests go on all the while.
LOAD_AHEAD_SECONDS = 2.0
# For a finished video whose length the chat doesn't say.
USUAL_VIDEO_SECONDS = 15.0
UPLOAD_PIECE_BYTES = 64 * 1024
# A type the app takes neither as a photo nor as a video.
REFUSED_TYPE = "application/octet-stream"


class Stopping:
    """Whether the robot should stop. The first ask lets an upload under way finish, since it
    may be the one that spans the switch; the second cuts it off."""

    def __init__(self) -> None:
        self.soon = threading.Event()
        self.now = threading.Event()

    def ask(self) -> None:
        (self.now if self.soon.is_set() else self.soon).set()


def page(machine: Machine, record: Record, stopping: Stopping) -> None:
    """Loads the page, the files it names when they are new, and which version is served."""
    seen_files: set[str] = set()
    version = None
    while not stopping.soon.is_set():
        shown = machine.send("page", "GET", "/", signed=False, wrong=_not_the_page)
        for file in _files_of(shown) if shown else []:
            if file not in seen_files and machine.send(
                "page", "GET", file, signed=False, wrong=_page_instead
            ):
                seen_files.add(file)
        served = machine.send("page", "GET", "/version.json", signed=False, wrong=_no_version)
        if served:
            now = served.json()["version"]
            if version is not None and now != version:
                record.note("new_version", "page", now)
            version = now
        stopping.soon.wait(PAGE_EVERY)


def _files_of(shown: Answer) -> list[str]:
    return re.findall(r'(?:src|href)="(/assets/[^"]+)"', shown.body.decode("utf-8", "replace"))


def _not_the_page(answer: Answer) -> str:
    return "" if _files_of(answer) else "isn't the app's page"


def _page_instead(answer: Answer) -> str:
    # The door gives the page for any file it doesn't have.
    is_page = (answer.headers.get("Content-Type") or "").startswith("text/html")
    return "gave the page instead of the file" if is_page else ""


def _no_version(answer: Answer) -> str:
    return "" if answer.json()["version"] else "names no version"


def chat(machine: Machine, chat_id: str, stopping: Stopping) -> None:
    """Asks for what is new in the chat as its page does (frontend/src/api.ts,
    getMessagesSince)."""
    after, changed = 0, ""
    while not stopping.soon.is_set():
        answer = machine.send(
            "chat",
            "GET",
            f"/api/sessions/{chat_id}/messages/?after={after}{changed}&picture_progress=1",
            headers={"X-Step-Line-Format": "parts"},
            wrong=lambda answer: "" if isinstance(answer.json(), list) else "isn't messages",
        )
        if answer:
            after = max([after, *(message["seq"] for message in answer.json())])
            changed = f"&changed_after={answer.headers.get('X-Message-Change') or 0}"
        stopping.soon.wait(POLL_EVERY)


def note(machine: Machine, own_chat: str, stopping: Stopping) -> None:
    """Saves a staff note on the robot's own chat: only staff read it, and saving one starts
    and sends nothing (backend/chat/notes.py, session_note, called without statuses)."""
    count = 0
    while not stopping.soon.is_set():
        count += 1
        text = f"Deploy check, note {count}"
        machine.send(
            "note",
            "PUT",
            f"/api/sessions/{own_chat}/notes/",
            json_body={"text": text},
            wrong=lambda answer, text=text: (
                "" if answer.json()["text"] == text else "didn't keep the note"
            ),
        )
        stopping.soon.wait(NOTE_EVERY)


def touch(machine: Machine, stopping: Stopping) -> None:
    """Says someone is using the page, as a visitor's page does (backend/activity/touches.py),
    so that a deploy that waits for people waits."""
    who = str(uuid.uuid4())
    while not stopping.soon.is_set():
        machine.send(
            "touch", "POST", "/api/touch/", json_body={"page": who}, signed=False, expected=(204,)
        )
        stopping.soon.wait(TOUCH_EVERY)


def video(
    machine: Machine,
    record: Record,
    part: str,
    path: str,
    seconds: float,
    signed: bool,
    stopping: Stopping,
) -> None:
    """Plays the video over and over the way a phone does: asks for its first two bytes to
    learn its size, then for one piece after another as the viewer gets near its end."""
    while not stopping.soon.is_set():
        _play_once(machine, record, part, path, seconds, signed, stopping)


def _play_once(
    machine: Machine,
    record: Record,
    part: str,
    path: str,
    seconds: float,
    signed: bool,
    stopping: Stopping,
) -> None:
    viewer = Playhead(time.monotonic())
    size, have = 0, 0
    while not stopping.soon.is_set():
        if size and have >= size:
            viewer.stood_still(time.monotonic())
            stopping.soon.wait(max(0.0, seconds - viewer.position))
            return
        last = min(have + VIDEO_PIECE_BYTES, size) - 1 if size else 1
        piece = machine.send(
            part,
            "GET",
            path,
            headers={"Range": f"bytes={have}-{last}"},
            signed=signed,
            expected=(206,),
            wrong=lambda answer, first=have, last=last: _wrong_piece(answer, first, last),
        )
        now = time.monotonic()
        if piece is None:
            stopping.soon.wait(TRY_AGAIN)
            continue
        if not size:
            size = int(piece.headers["Content-Range"].rpartition("/")[2])
            continue
        have = last + 1
        stood = viewer.loaded(seconds * have / size, now)
        if stood > LONGEST_STALL_SECONDS:
            record.failed(part, f"the video stood still for {stood:.1f} s")
        stopping.soon.wait(max(0.0, seconds * have / size - viewer.position - LOAD_AHEAD_SECONDS))
    stood = viewer.stood_still(time.monotonic())
    if have < size and stood > LONGEST_STALL_SECONDS:
        record.failed(part, f"the video stood still for {stood:.1f} s, until the robot stopped")


def _wrong_piece(answer: Answer, first: int, last: int) -> str:
    given = answer.headers.get("Content-Range") or ""
    if not given.startswith(f"bytes {first}-{last}/") or len(answer.body) != last - first + 1:
        return f"gave {len(answer.body)} bytes as {given!r}, not bytes {first}-{last}"
    return ""


def upload(
    machine: Machine,
    record: Record,
    own_chat: str,
    megabytes: float,
    seconds: float,
    stopping: Stopping,
) -> None:
    """Sends a large file slowly, again and again, to where the chat box sends files, in a form
    the app reads to its end and then refuses, so that nothing is kept and no agent starts.

    A message the app keeps always starts the agent (backend/chat/api.py, _send). So both files
    here have a type the app refuses, each enough to refuse the message (SendSerializer, checked
    before anything is saved). The second is the last thing sent and has a new random name each
    time: a refusal that names it can only come from an app that read the upload to its end."""
    kept = threading.Event()

    def wrong(answer: Answer, last_file: str) -> str:
        if answer.status == 201:
            # Can't happen while the app refuses these types. If it ever does, no agent works on.
            kept.set()
            machine.send("upload", "POST", f"/api/sessions/{own_chat}/pause/", json_body={})
            return "kept the upload as a message, so the robot paused its chat and sends no more"
        return _not_whole(answer, last_file)

    while not stopping.soon.is_set() and not kept.is_set():
        last_file = f"last-{uuid.uuid4()}.bin"
        body, headers = _form(int(megabytes * 1_000_000), last_file)
        whole = machine.send(
            "upload",
            "POST",
            f"/api/sessions/{own_chat}/messages/",
            body=_slowly(body, int(headers["Content-Length"]), seconds, stopping.now),
            headers=headers,
            expected=(400, 201),
            may_be_slow=True,
            wrong=lambda answer, name=last_file: wrong(answer, name),
        )
        if whole:
            record.note("upload_whole", "upload", f"{megabytes:g} MB arrived whole")
        else:
            stopping.soon.wait(TRY_AGAIN)


BIG_FILE = "deploy-check.bin"


def _not_whole(answer: Answer, last_file: str) -> str:
    refused: dict[str, Any] = answer.json()
    if last_file not in str(refused.get("photos")) or BIG_FILE not in str(refused.get("videos")):
        return f"refused the upload without reading it to its end: {str(refused)[:200]}"
    return ""


def _form(size: int, last_file: str) -> tuple[Iterator[bytes], dict[str, str]]:
    """The form's bytes and its headers: a file of `size` bytes among the videos, then a tiny
    one among the photos."""
    edge = uuid.uuid4().hex

    def file_head(field: str, name: str) -> bytes:
        return (
            f'--{edge}\r\nContent-Disposition: form-data; name="{field}"; filename="{name}"\r\n'
            f"Content-Type: {REFUSED_TYPE}\r\n\r\n"
        ).encode()

    first = file_head("videos", BIG_FILE)
    end = b"\r\n" + file_head("photos", last_file) + f"last\r\n--{edge}--\r\n".encode()

    def pieces() -> Iterator[bytes]:
        yield first
        for sent in range(0, size, UPLOAD_PIECE_BYTES):
            yield bytes(min(UPLOAD_PIECE_BYTES, size - sent))
        yield end

    return pieces(), {
        "Content-Type": f"multipart/form-data; boundary={edge}",
        "Content-Length": str(len(first) + size + len(end)),
    }


class CutOff(Exception):
    """The robot was told twice to stop, in the middle of an upload."""


def _slowly(
    body: Iterator[bytes], size: int, seconds: float, cut: threading.Event
) -> Iterator[bytes]:
    began, sent = time.monotonic(), 0
    for piece in body:
        if cut.wait(max(0.0, began + seconds * sent / size - time.monotonic())):
            raise CutOff
        yield piece
        sent += len(piece)


def own_chat(machine: Machine) -> str:
    """A new, empty chat of the machine's own staff account, for the note and the upload."""
    made = machine.send("setup", "POST", "/api/sessions/", json_body={}, expected=(201,))
    if made is None:
        raise Refused("Couldn't make the robot's own chat.")
    chat_id = str(made.json()["id"])
    machine.send(
        "setup", "PATCH", f"/api/sessions/{chat_id}/", json_body={"name": "Deploy check (robot)"}
    )
    return chat_id


def hide_chat(machine: Machine, chat_id: str) -> None:
    machine.send("setup", "DELETE", f"/api/sessions/{chat_id}/", expected=(204,))
