"""Prototype: render the Producer's Claude conversation so nothing sent is ever changed.

- Every picture goes by its Files API id (`claude_files`).
- A picture already shown earlier is not sent again: the later answer names it by label.
- Once a compaction block is saved for the session, it takes the place of the messages it
  summarized, and the app's note (photos in use, tip pages) follows the turns kept then.
- Cache marks: end of tools + instructions, the previous request's end, the new end.
- One meter line per request.

The session's state is a JSON file per session (`state` / `save_state`)."""

import fcntl
import hashlib
import json
import logging
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from django.conf import settings

from . import claude_files
from .types import Happened, LoadedImage, Said, Shown, StepFinished, ToolUse, TurnRequest

logger = logging.getLogger(__name__)

# The Producer's session for the turn being taken (set by agents.loop before each turn).
current_session: ContextVar[str | None] = ContextVar("keep_everything_session", default=None)

MARK = {"type": "ephemeral"}
COMPACT_BETA = "compact-2026-09-04"
_THINKING_BLOCKS = frozenset({"thinking", "redacted_thinking"})
ALREADY_SHOWN = " (this picture was already shown earlier in the conversation; not sent again)"


def _folder() -> Path:
    folder = Path(settings.KEEP_EVERYTHING_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@contextmanager
def locked_state(session_id: str) -> Iterator[dict[str, Any]]:
    path = _folder() / f"{session_id}.json"
    with open(str(path) + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = json.loads(path.read_text()) if path.exists() else {}
        yield data
        path.write_text(json.dumps(data, indent=1))
        fcntl.flock(lock, fcntl.LOCK_UN)


def state(session_id: str) -> dict[str, Any]:
    path = _folder() / f"{session_id}.json"
    return json.loads(path.read_text()) if path.exists() else {}


def meter(session_id: str, line: dict[str, Any]) -> None:
    with open(_folder() / f"{session_id}-meter.jsonl", "a") as out:
        out.write(json.dumps(line) + "\n")
    logger.warning("KEEP_METER %s", json.dumps(line))


def item_id(each: Happened) -> str:
    return hashlib.sha1(each.model_dump_json().encode()).hexdigest()


class Rendered:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.pictures_sent = 0
        # Full-conversation coordinates (before any swap) of the last conversation block.
        self.end: tuple[int, int] | None = None
        # How many messages a saved compaction replaces, and the full message count.
        self.swapped = 0


def render(
    request: TurnRequest,
    client: Any,
    *,
    with_thinking: bool = True,
    upto_items: int | None = None,
) -> Rendered:
    """The conversation as Claude messages, the swap applied. `upto_items` renders only the
    first items (for a compaction request: the conversation as it stands)."""
    session_id = current_session.get()
    saved = state(session_id) if session_id else {}
    notes = saved.get("notes", [])
    images = iter(request.images)
    out = Rendered()
    messages = out.messages
    pending: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(role: str, blocks: list[dict[str, Any]]) -> None:
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})

    def flush() -> None:
        if pending:
            add("user", pending.copy())
            pending.clear()

    def picture_blocks(text: str, pictures: Sequence[Shown]) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = [{"type": "text", "text": text or "(empty)"}]
        for picture in pictures:
            image: LoadedImage = next(images)
            assert (image.label, image.key) == (picture.label, picture.key)
            if picture.key in seen:
                blocks.append({"type": "text", "text": image.label + ALREADY_SHOWN})
                continue
            seen.add(picture.key)
            blocks.extend(
                [
                    {"type": "text", "text": image.label},
                    {
                        "type": "image",
                        "source": {
                            "type": "file",
                            "file_id": claude_files.file_id(
                                client, image.key, image.label, image.media_type, image.data
                            ),
                        },
                    },
                ]
            )
            out.pictures_sent += 1
        return blocks

    conversation = list(request.handoff.conversation)
    if upto_items is not None:
        conversation = conversation[:upto_items]
    ids = [item_id(each) for each in conversation]
    # Where each saved note goes: right after the item that was last when it was made.
    note_after: dict[int, list[dict[str, Any]]] = {}
    for note in notes:
        index = _last_index(ids, note["after_item"])
        if index is not None:
            note_after.setdefault(index, []).append(note)

    for index, each in enumerate(conversation):
        if isinstance(each, Said):
            flush()
            add(
                "user" if each.by == "user" else "assistant",
                picture_blocks(each.text, each.pictures),
            )
        elif isinstance(each, StepFinished):
            flush()
            add("user", picture_blocks(f"[System note] {each.text}", each.pictures))
        else:
            assert isinstance(each, ToolUse)
            thinking = (
                [item for item in each.reasoning if item.get("type") in _THINKING_BLOCKS]
                if with_thinking
                else []
            )
            use = {
                "type": "tool_use",
                "id": each.call_id,
                "name": each.tool,
                "input": each.arguments,
            }
            if each.reasoning:
                flush()
            if messages and messages[-1]["role"] == "assistant":
                messages[-1]["content"] = thinking + messages[-1]["content"] + [use]
            else:
                add("assistant", thinking + [use])
            pending.append(
                {
                    "type": "tool_result",
                    "tool_use_id": each.call_id,
                    "content": picture_blocks(each.result, each.pictures),
                }
            )
        for note in note_after.get(index, []):
            flush()
            # Pictures summarized away are gone: from here on, only what follows counts.
            seen = set(note["picture_keys"])
            add("user", note["blocks"])
            out.pictures_sent += sum(block["type"] == "image" for block in note["blocks"])
    flush()
    if messages:
        out.end = (len(messages) - 1, len(messages[-1]["content"]) - 1)
    compaction = saved.get("compaction")
    if compaction:
        k = compaction["k"]
        if len(messages) > k:
            _check_prefix(compaction, messages[:k])
            messages[:k] = [{"role": "assistant", "content": [compaction["block"]]}]
            out.swapped = k
    if messages and messages[0]["role"] != "user" and not out.swapped:
        messages.insert(0, {"role": "user", "content": [{"type": "text", "text": "(start)"}]})
        out.swapped = -1  # one message added in front
    return out


def _last_index(ids: list[str], wanted: str) -> int | None:
    for index in range(len(ids) - 1, -1, -1):
        if ids[index] == wanted:
            return index
    return None


def _digest(messages: list[dict[str, Any]]) -> str:
    return hashlib.sha1(json.dumps(messages, sort_keys=True).encode()).hexdigest()


def _check_prefix(compaction: dict[str, Any], summarized: list[dict[str, Any]]) -> None:
    if compaction.get("digest") and _digest(summarized) != compaction["digest"]:
        logger.warning("KEEP_EVERYTHING the summarized messages changed since the summary")


def shifted(coords: tuple[int, int] | list[int] | None, swapped: int) -> tuple[int, int] | None:
    """Full-conversation coordinates in the request actually sent."""
    if coords is None:
        return None
    message, block = coords
    if swapped == -1:
        return (message + 1, block)
    if swapped:
        if message < swapped:
            return None
        return (message - swapped + 1, block)
    return (message, block)


def mark(messages: list[dict[str, Any]], coords: tuple[int, int] | None) -> None:
    if coords is None:
        return
    message, block = coords
    if 0 <= message < len(messages) and 0 <= block < len(messages[message]["content"]):
        messages[message]["content"][block]["cache_control"] = MARK


def system_with_mark(instructions: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": instructions, "cache_control": MARK}]


def request_megabytes(body: dict[str, Any]) -> float:
    return round(len(json.dumps(body, default=str).encode()) / 1_000_000, 2)


def now() -> float:
    return time.time()
