"""Prototype: each picture is uploaded to Anthropic's Files API once and sent by its id.

The map from file-store key to file id is a JSON file shared by every worker process."""

import fcntl
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from django.conf import settings


def _path() -> Path:
    folder = Path(settings.KEEP_EVERYTHING_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "claude-files.json"


@contextmanager
def _locked() -> Iterator[dict[str, Any]]:
    path = _path()
    with open(str(path) + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        known = json.loads(path.read_text()) if path.exists() else {}
        before = dict(known)
        yield known
        if known != before:
            path.write_text(json.dumps(known))
        fcntl.flock(lock, fcntl.LOCK_UN)


def known(key: str) -> str | None:
    path = _path()
    if not path.exists():
        return None
    return json.loads(path.read_text()).get(key)


def file_id(client: Any, key: str, label: str, media_type: str, data: bytes) -> str:
    """The picture's file id, uploading it the first time it is sent."""
    with _locked() as ids:
        if key in ids:
            return str(ids[key])
        if not data:
            raise RuntimeError(f"picture {key} has no id and no bytes to upload")
        extension = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(
            media_type, "jpg"
        )
        uploaded = client.files.upload(file=(f"picture.{extension}", data, media_type))
        ids[key] = uploaded.id
        return str(uploaded.id)
