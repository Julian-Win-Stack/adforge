"""Plays a user against a machine until stopped, and counts every request that failed: run it
around a deploy (README.md beside this file).

  python robot.py <run-dir> --chat <id> [--api https://<SITE_ADDRESS>] [--read-only] [--touch]
  python robot.py <run-dir> --mark "deploy starts"

Exits 0 when nothing failed, 1 when something did or a part never ran, 2 when it can't start."""

import argparse
import functools
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import parts
from machine import Machine, Refused, address_of, key_of
from record import Record, in_words, mark

# A page may take two minutes to open (browser.py, OPEN_TIMEOUT_MS), and both tabs then close.
BROWSER_ENDS_WITHIN = 150


def options(given: list[str]) -> argparse.Namespace:
    ask = argparse.ArgumentParser(description="Play a user during a deploy, count failures.")
    ask.add_argument("run_dir", type=Path, help="a new folder for this run's record")
    ask.add_argument("--mark", metavar="TEXT", help="write TEXT into a running robot's record")
    ask.add_argument("--chat", help="the id of a staff test chat with a finished video")
    ask.add_argument("--api", default=os.environ.get("ADFORGE_API", ""), help="or ADFORGE_API")
    ask.add_argument(
        "--read-only", action="store_true", help="no note, no upload, no chat of its own"
    )
    ask.add_argument(
        "--touch",
        action="store_true",
        help="count as someone using the app: a deploy on the quiet path then waits",
    )
    ask.add_argument("--no-browser", action="store_true", help="leave the real browser out")
    ask.add_argument("--upload-mb", type=float, default=300)
    ask.add_argument("--upload-seconds", type=float, default=180)
    return ask.parse_args(given)


def look_up(machine: Machine, chat_id: str, read_only: bool) -> dict[str, Any]:
    """The chat's newest finished video and a working shared link's code, after making sure the
    chat is no shop's, nor one staff made for a shop: an opened link shows as that shop's."""
    found = machine.send("setup", "GET", f"/api/sessions/{quote(chat_id, safe='')}/")
    everyone = machine.send("setup", "GET", "/api/activity/", may_be_slow=True)
    made_for = machine.send("setup", "GET", f"/api/outreach/chats/{quote(chat_id, safe='')}/")
    if found is None or everyone is None or made_for is None:
        raise Refused(f"Couldn't read chat {chat_id} and the machine's accounts with this key.")
    chat = found.json()
    shops = {str(person["email"]).lower() for person in everyone.json()["people"]}
    if chat["owner_email"] and chat["owner_email"].lower() in shops:
        raise Refused("That chat is a shop's. Give a staff test chat.")
    if made_for.json()["about"] or made_for.json()["chat"]:
        raise Refused("That chat was made for a shop. Give a chat made only for testing.")
    videos = [
        (message["seq"], file)
        for message in chat["messages"]
        for file in message["attachments"]
        if file.get("finished_ad")
    ]
    if not videos:
        raise Refused("That chat has no finished video to play.")
    seq, video = videos[-1]
    return {
        "media": quote(urlsplit(video["url"]).path, safe="/%"),
        "seconds": video.get("seconds") or parts.USUAL_VIDEO_SECONDS,
        "code": _link_code(machine, chat_id, seq, video["position"], read_only),
    }


def _link_code(machine: Machine, chat_id: str, seq: int, position: int, read_only: bool) -> str:
    if not read_only:
        path = f"/api/sessions/{chat_id}/messages/{seq}/attachments/{position}/share/"
        shared = machine.send("setup", "POST", path, json_body={}, expected=(200, 201))
        if shared is None:
            raise Refused("Couldn't get a shared link for the chat's video.")
        return str(shared.json()["link"]).rpartition("/")[2]
    links = machine.send("setup", "GET", "/api/activity/links/", may_be_slow=True)
    for link in links.json()["shared_videos"] if links else []:
        if link["session"]["id"] == chat_id and link["stopped_at"] is None:
            return str(link["link"]).rpartition("/")[2]
    raise Refused("Read-only needs a video of that chat shared already: press Share on it first.")


def run(asked: argparse.Namespace, key: str, stopping: parts.Stopping) -> dict[str, Any]:
    """Plays until `stopping`, and gives the whole result."""
    browse = None
    if not asked.no_browser:
        try:
            from browser import browse
        except ImportError:
            raise Refused(
                "Playwright isn't installed: start with `uv run --with playwright` (README.md), "
                "or leave the browser out with --no-browser."
            ) from None
    address = address_of(asked.api)
    chat = look_up(Machine(address, key), asked.chat, asked.read_only)

    names = ["page", "chat", "media video", "shared video"]
    names += [] if asked.read_only else ["note", "upload"]
    names += ["touch"] if asked.touch else []
    names += ["chat tab", "video tab"] if browse else []
    try:
        record = Record(
            asked.run_dir, {"machine": address, "read_only": asked.read_only, "parts": names}
        )
    except FileExistsError:
        raise Refused(f"{asked.run_dir} holds a run already. Give a new folder.") from None
    machine = Machine(address, key, record)
    own = None if asked.read_only else parts.own_chat(machine)

    play = functools.partial(
        parts.video, machine, record, seconds=chat["seconds"], stopping=stopping
    )
    work: dict[str, Callable[[], None]] = {
        "page": lambda: parts.page(machine, record, stopping),
        "chat": lambda: parts.chat(machine, asked.chat, stopping),
        "media video": lambda: play(part="media video", path=chat["media"], signed=True),
        "shared video": lambda: play(
            part="shared video", path=f"/shared/{chat['code']}/video.mp4", signed=False
        ),
    }
    if own:
        work["note"] = lambda: parts.note(machine, own, stopping)
        work["upload"] = lambda: parts.upload(
            machine, record, own, asked.upload_mb, asked.upload_seconds, stopping
        )
    if asked.touch:
        work["touch"] = lambda: parts.touch(machine, stopping)
    if browse:
        work["browser"] = lambda: browse(machine, record, asked.chat, chat["code"], stopping)

    threads = [
        # A stuck browser mustn't keep the robot from ending, so no thread does.
        threading.Thread(
            target=_keep_going, args=(record, name, does, stopping), name=name, daemon=True
        )
        for name, does in work.items()
    ]
    for thread in threads:
        thread.start()
    print(f"Playing a user on {address}. Ctrl-C stops it.", flush=True)
    for thread in threads:
        _wait_for(thread, record, stopping)
    if own:
        parts.hide_chat(machine, own)
    return record.close()


def _wait_for(thread: threading.Thread, record: Record, stopping: parts.Stopping) -> None:
    """Until a part has ended. A tab that crashes or freezes while it is asked something never
    answers (seen with Playwright 1.56), so the browser gets a limit once the robot stops."""
    stopped = 0.0
    while thread.is_alive():
        # Woken each second, so that Ctrl-C is heard.
        thread.join(1)
        if stopping.soon.is_set():
            stopped = stopped or time.monotonic()
            if thread.name == "browser" and time.monotonic() - stopped > BROWSER_ENDS_WITHIN:
                record.failed("browser", "the browser stopped answering")
                return


def _keep_going(
    record: Record, name: str, does: Callable[[], None], stopping: parts.Stopping
) -> None:
    """One part, begun again if the robot itself breaks: a silent part would look like a pass."""
    while not stopping.soon.is_set():
        try:
            does()
            return
        except parts.CutOff:
            record.note("cut_off", name, "an upload was cut off by the second stop (not counted)")
            return
        except Exception as error:
            record.failed(name, f"the robot itself broke: {type(error).__name__}: {error}"[:500])
            stopping.soon.wait(parts.TRY_AGAIN)


def main(given: list[str]) -> int:
    asked = options(given)
    try:
        if asked.mark is not None:
            mark(asked.run_dir, asked.mark)
            return 0
        key = key_of(os.environ.get("ADFORGE_MACHINE_KEY", ""))
        if not (asked.api and asked.chat):
            raise Refused("Give --chat and --api (or ADFORGE_API).")
        stopping = parts.Stopping()

        def stop(*_: object) -> None:
            stopping.ask()
            print("Stopping once an upload under way ends. Again: stop now.", flush=True)

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        result = run(asked, key, stopping)
    except (Refused, FileNotFoundError) as why:
        print(why, file=sys.stderr)
        return 2
    print(in_words(result))
    print(f"\nEverything is in {asked.run_dir / 'result.json'}")
    return 1 if result["failures"] or result["not_checked"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
