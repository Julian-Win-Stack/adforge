"""The one piece of code that touches files. Local disk for now (MEDIA_ROOT); moving to
object storage means changing the STORAGES setting, not the code that calls this."""

import io
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import PIL.Image
from django.core.files.base import ContentFile, File
from django.core.files.storage import default_storage


def save(name: str, data: bytes) -> str:
    """Store `data` and return the key to find it again. Never overwrites: if `name` is
    already taken, the key gets a unique suffix."""
    return default_storage.save(name, ContentFile(data))


def save_file(name: str, path: Path) -> str:
    """Store the file at `path`, read as it is copied, never whole in memory; as `save`."""
    with path.open("rb") as given:
        return default_storage.save(name, File(given))


def save_upload(name: str, upload: File[bytes]) -> str:
    """Store a file sent to the app, copied in chunks from where it was received (its
    temporary file for a big one), never whole in memory; as `save`."""
    return default_storage.save(name, upload)


def save_once(name: str, make: Callable[[], bytes], *, whole: Callable[[bytes], bool]) -> str:
    """Store what `make` gives as `name`, unless something `whole` is already kept there: for a
    file whose name says what is in it, so asking for it again finds the one already made. A
    file left half-written (a worker stopped while saving it) is made again."""
    if default_storage.exists(name):
        if whole(read(name)):
            return name
        default_storage.delete(name)
    return save(name, make())


def keep_as(name: str, data: bytes) -> None:
    """Store `data` as exactly `name`, replacing what is there: for a file whose name says
    what is in it, so any process asking for it finds it. Written whole or not at all, so a
    reader never sees half a file, even with another process writing the same name."""
    path = path_of(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".writing-", delete=False) as out:
        writing = Path(out.name)
    try:
        with writing.open("wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        writing.chmod(0o644)
        os.replace(writing, path)
    finally:
        writing.unlink(missing_ok=True)


def read_if_kept(key: str) -> bytes | None:
    """The file at `key`, marked used now (as `used`), or None when nothing is kept there."""
    if not used(key):
        return None
    try:
        return read(key)
    except FileNotFoundError:
        return None


def read(key: str) -> bytes:
    with default_storage.open(key, "rb") as stored:
        data: bytes = stored.read()
    return data


def opened(key: str) -> File[bytes]:
    """The stored file, open for reading, to be sent as it is read; the caller closes it."""
    stored: File[bytes] = default_storage.open(key, "rb")
    return stored


def copy_to(key: str, path: Path) -> None:
    with default_storage.open(key, "rb") as stored, path.open("wb") as output:
        shutil.copyfileobj(stored, output)


def path_of(key: str) -> Path:
    """Where the stored file is on this machine's disk, for a fix made to it in place."""
    return Path(default_storage.path(key))


def url(key: str) -> str:
    return default_storage.url(key)


def exists(key: str) -> bool:
    return bool(default_storage.exists(key))


def used(key: str) -> bool:
    """Whether the file at `key` is still kept, marking it changed now when it is, so a
    clean-up by age (`delete_old`) counts from its last use, not from when it was written."""
    try:
        os.utime(default_storage.path(key))
    except FileNotFoundError:
        return False
    return True


def delete(key: str) -> None:
    """Remove a file the shop owner withdrew before it was used."""
    default_storage.delete(key)


def delete_old(named: re.Pattern[str], before: datetime) -> tuple[int, int]:
    """Delete each file at the store's top level whose whole name matches `named` and that
    was last changed before `before`; how many files and bytes went. The folder is read as
    it is walked, never listed whole, and a file already gone is passed over, so a second
    run, or one after a stop halfway, deletes only what is left."""
    count = size = 0
    with os.scandir(default_storage.path("")) as entries:
        for entry in entries:
            if not named.fullmatch(entry.name):
                continue
            try:
                kept = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not entry.is_file(follow_symlinks=False) or kept.st_mtime >= before.timestamp():
                continue
            default_storage.delete(entry.name)
            count += 1
            size += kept.st_size
    return count, size


def whole_picture(data: bytes) -> bool:
    """Whether `data` decodes as a whole picture, not one a stopped worker left half-saved: a
    `whole` check for `save_once`."""
    try:
        PIL.Image.open(io.BytesIO(data)).load()
    except OSError, PIL.Image.DecompressionBombError:
        return False
    return True
