"""A chat as a set, over the app's own address (spec #1590, ticket #1598).

The test machine answers `GET /api/sessions/<id>/bench-set/` with one tar archive holding
exactly what `bench_save` writes for that chat (bench/sets.py): manifest.json, rows/ and
files/. `bench_fetch` on another machine downloads it with the machine key and unpacks it
into a folder `bench_load` loads. Staff only: the archive holds every row and file of the
chat, the owner's account included."""

import json
import os
import shutil
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from urllib.parse import urlencode

from bench import sets

MACHINE_KEY = "ADFORGE_MACHINE_KEY"
READ_SIZE = 1 << 20


def archive(session_id: str, *, clips: bool, while_working: bool) -> IO[bytes]:
    """The chat's set as an uncompressed tar archive (its rows are compressed already, its
    files are pictures and videos), in a temporary file opened for reading. The file has no
    name left on disk: it is gone once the answer closes it. Raises sets.Refused."""
    with tempfile.TemporaryDirectory(prefix="bench-set-") as made:
        folder = Path(made) / "set"
        sets.save(folder, [session_id], clips=clips, while_working=while_working)
        packed = tempfile.TemporaryFile(prefix="bench-set-", suffix=".tar")
        try:
            with tarfile.open(fileobj=packed, mode="w") as tar:
                for path in sorted(folder.rglob("*")):
                    if path.is_file():
                        tar.add(path, arcname=path.relative_to(folder).as_posix())
            packed.seek(0)
        except BaseException:
            packed.close()
            raise
    return packed


class KeyRefused(Exception):
    """The machine refused the key, or no key was given."""


@dataclass(frozen=True)
class Fetched:
    bytes: int
    seconds: float


def api_address(address: str) -> str:
    """The machine's API address from its app address, with or without `/api`."""
    address = address.rstrip("/")
    return address if address.endswith("/api") else f"{address}/api"


def fetch(
    address: str, session_id: str, folder: Path, *, clips: bool, while_working: bool
) -> Fetched:
    """Download the chat's set from the machine at `address` with ADFORGE_MACHINE_KEY and
    unpack it into the new folder `folder`. Raises KeyRefused, or sets.Refused when the
    folder isn't empty or the machine answers with a reason."""
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise sets.Refused(f"{folder} isn't empty: fetch a set into a new folder.")
    key = os.environ.get(MACHINE_KEY, "")
    if not key:
        raise KeyRefused
    query = urlencode(
        {
            name: "1" if on else "0"
            for name, on in (("clips", clips), ("while_working", while_working))
        }
    )
    url = f"{api_address(address)}/sessions/{session_id}/bench-set/?{query}"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    began = time.monotonic()
    with tempfile.TemporaryFile(prefix="bench-fetch-", suffix=".tar") as packed:
        try:
            with urllib.request.urlopen(request, timeout=300) as answer:
                shutil.copyfileobj(answer, packed, READ_SIZE)
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise KeyRefused from error
            raise sets.Refused(f"The machine answered {error.code}: {_reason(error)}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", None) or error
            raise sets.Refused(f"Can't reach {address}: {reason}") from error
        size = packed.tell()
        packed.seek(0)
        folder.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=packed, mode="r") as tar:
            tar.extractall(folder, filter="data")
    return Fetched(size, time.monotonic() - began)


def _reason(error: urllib.error.HTTPError) -> str:

    body = error.read()
    try:
        detail = json.loads(body).get("detail")
    except ValueError, AttributeError:
        detail = None
    return str(detail or body[:300].decode(errors="replace") or error.reason)
