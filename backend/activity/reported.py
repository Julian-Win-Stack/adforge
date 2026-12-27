"""What each kind of reported row keeps in its details (spec #2138, "The report"), and how each
piece is read: strings cut to a limit, numbers checked, and anything of the wrong type left out.
What a person typed, a file's name, copied text, a link's token and the values in an address's
query are never among them, whatever the page sent."""

import math
import re
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from .models import Row

NAME_LIMIT = 80
SAID_LIMIT = 200
ADDRESS_LIMIT = 500
WORD_LIMIT = 20
ZONE_LIMIT = 64
MOST_KEYS = 20
CUT = "…"

# A part of an address that says where, not who: a plain word, a number or a chat's id. A link's
# token is random letters of both cases and digits, so it is none of these.
_PLAIN_PART = re.compile(
    r"[a-z]{1,20}(?:-[a-z]{1,20}){0,4}"
    r"|\d{1,12}"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_PLAIN_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,29}")
_HOST = re.compile(r"([a-z0-9.-]{1,253})(?::\d+)?")
# In an error's own words: a whole address, a query after a path, and a long random run.
_WHOLE_ADDRESS = re.compile(r"\w+://[^\s\"'<>()]+")
_QUERY = re.compile(r"(/[^\s\"'?#]*)[?#][^\s\"'<>()]*")
_TOKEN = re.compile(r"[\w-]{32,}")

type _Reader = Callable[[object], Any]


def text(value: object, limit: int) -> str:
    """The words cut to `limit`, blank for anything else. A NUL, or half an emoji the page cut in
    two, is left out: the database takes neither, and would refuse the whole call."""
    if not isinstance(value, str):
        return ""
    return value[:limit].replace("\x00", "").encode("utf-8", "ignore").decode()


# More than this is no real number of seconds, characters or presses (it is 300 years), and a
# sum or a time made from much more fails.
MOST = 10_000_000_000


def number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        found = float(value)
    except OverflowError:
        return None
    return found if math.isfinite(found) else None


def address(value: object) -> str:
    """A video's address as the page gave it, without its query."""
    return re.split(r"[?#]", text(value, ADDRESS_LIMIT), maxsplit=1)[0]


def cut_path(path: str) -> str:
    """A path with every part that could be a link's token as "…", and no query."""
    parts = re.split(r"[?#]", path, maxsplit=1)[0].split("/")
    return "/".join(one if not one or _PLAIN_PART.fullmatch(one) else CUT for one in parts)


def _video(value: object) -> str | None:
    return address(value) if isinstance(value, str) else None


def _words(limit: int) -> _Reader:
    return lambda value: text(value, limit) if isinstance(value, str) else None


def _one_of(*words: str) -> _Reader:
    return lambda value: value if isinstance(value, str) and value in words else None


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def amount(value: object) -> float | None:
    found = number(value)
    return min(found, MOST) if found is not None and found >= 0 else None


def _count(value: object) -> int | None:
    found = amount(value)
    return int(found) if found is not None else None


def _path(value: object) -> str | None:
    return cut_path(text(value, ADDRESS_LIMIT)) if isinstance(value, str) else None


def _host(value: object) -> str | None:
    """Another site's address as its host alone. Nothing for one with no host (mailto:)."""
    if not isinstance(value, str) or not value:
        return "" if value == "" else None
    given = text(value, ADDRESS_LIMIT).strip().lower()
    if "//" in given.split("?", 1)[0]:
        try:
            return urlsplit(given).hostname
        except ValueError:
            return None
    found = _HOST.fullmatch(re.split(r"[/?#]", given, maxsplit=1)[0])
    return found[1] if found else None


def _leads_to(value: object) -> str | None:
    """Where a link leads: on this site its path, still whole so that `recording` can say what
    file it is (it cuts every other path), on another site only the host."""
    if isinstance(value, str) and value.startswith("/") and not value.startswith("//"):
        return address(value)
    return _host(value)


def _keys(value: object) -> list[str] | None:
    """The names of a query's keys. One that is no plain name may be a value, so it is cut."""
    if not isinstance(value, list):
        return None
    names = [one for one in value[:MOST_KEYS] if isinstance(one, str)]
    return [one if _PLAIN_KEY.fullmatch(one) else CUT for one in names]


def _message(value: object) -> str | None:
    """An error's words, which may quote an address."""
    if not isinstance(value, str):
        return None
    said = _WHOLE_ADDRESS.sub(lambda found: _host(found[0]) or CUT, value[: 5 * SAID_LIMIT])
    return text(_TOKEN.sub(CUT, _QUERY.sub(r"\1", said)), SAID_LIMIT)


def _where(value: object) -> str | None:
    """Where an error was: a file's name and line, without the folders or query before the line."""
    if not isinstance(value, str):
        return None
    last = re.sub(r"[?#][^:]*", "", value[: 5 * SAID_LIMIT]).rsplit("/", 1)[-1]
    return text(_TOKEN.sub(CUT, last), NAME_LIMIT)


def _moved(value: object) -> bool | float | None:
    return value if isinstance(value, bool) else amount(value)


_name = _words(NAME_LIMIT)
_word = _words(WORD_LIMIT)

_DETAILS: dict[str, dict[str, _Reader]] = {
    Row.Kind.PLAY: {
        "started": _flag,
        "auto": _flag,
        "watched": amount,
        "starts": _count,
        "pauses": _count,
        "seeks": _count,
        "back": _count,
        "waited": amount,
        "stalled": amount,
        "sound": _flag,
        "fullscreen": _flag,
        "rate": amount,
        "stopped": _one_of("ended", "paused", "left", "switched", ""),
        "area": _name,
        "thing": _name,
    },
    Row.Kind.DOWNLOAD: {
        "video": _video,
        "how": _one_of("link", "share_menu"),
        "name": _name,
        "area": _name,
    },
    Row.Kind.DOWNLOAD_STOPPED: {
        "video": _video,
        "why": _one_of("closed", "failed"),
        "area": _name,
    },
    Row.Kind.MENU_OPENED: {
        "on": _one_of("video", "picture", "sound"),
        "file": _leads_to,
        "blocked": _flag,
        "area": _name,
        "thing": _name,
    },
    Row.Kind.CLICK: {
        "thing": _name,
        "to": _leads_to,
        "new_tab": _flag,
        "state": _one_of("on", "off", "opened", "closed"),
        "off": _flag,
    },
    Row.Kind.PICKED: {"name": _name, "choice": _name, "area": _name, "thing": _name},
    Row.Kind.KEY: {"key": _one_of("Escape"), "area": _name},
    Row.Kind.TYPING: {"seconds": amount, "chars": _count, "pasted": _flag},
    Row.Kind.FILES_PICKED: {
        "name": _name,
        "area": _name,
        "how": _one_of("picker", "drop", "paste"),
        "count": _count,
        "pictures": _count,
        "videos": _count,
        "others": _count,
        "bytes": _count,
    },
    Row.Kind.COPIED: {
        "how": _one_of("copy", "cut"),
        "from": _one_of("box", "page"),
        "chars": _count,
        "area": _name,
    },
    Row.Kind.SCROLL: {
        "area": _name,
        "seconds": amount,
        "up": _flag,
        "reached": _one_of("top", "bottom", ""),
    },
    Row.Kind.SEEN: {"name": _name, "area": _name, "thing": _name},
    Row.Kind.PAGE_LOADED: {
        "how": _one_of("navigate", "reload", "back_forward"),
        "path": _path,
        "keys": _keys,
        "from": _host,
        "ready_ms": amount,
        "screen_w": _count,
        "screen_h": _count,
        "ratio": amount,
        "touch": _flag,
        "zone": _words(ZONE_LIMIT),
        "language": _words(ZONE_LIMIT),
        "connection": _word,
    },
    Row.Kind.PAGE_SHOWN: {"path": _path, "keys": _keys},
    Row.Kind.APP_ERROR: {
        "message": _message,
        "where": _where,
        "how": _one_of("error", "promise"),
        "times": _count,
    },
    Row.Kind.SLOW_CALL: {"method": _word, "path": _path, "ms": amount, "status": _count},
    Row.Kind.OFFLINE: {"seconds": amount},
    Row.Kind.FAILED_CALL: {"times": _count, "seconds": amount},
    Row.Kind.VIDEO_FAILED: {"area": _name},
    Row.Kind.SHARED_STAY: {"seconds": amount, "active_seconds": amount, "scrolled": _moved},
}
# Kinds whose rows are all in the table above. The others keep what they always did
# (recording.py:_row), with these beside it.
WHOLE = frozenset(
    {
        Row.Kind.DOWNLOAD,
        Row.Kind.DOWNLOAD_STOPPED,
        Row.Kind.MENU_OPENED,
        Row.Kind.PICKED,
        Row.Kind.KEY,
        Row.Kind.FILES_PICKED,
        Row.Kind.COPIED,
        Row.Kind.SCROLL,
        Row.Kind.SEEN,
        Row.Kind.PAGE_LOADED,
        Row.Kind.PAGE_SHOWN,
        Row.Kind.APP_ERROR,
        Row.Kind.SLOW_CALL,
        Row.Kind.OFFLINE,
    }
)


def details(kind: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """What a report of this kind gave of the details in the table, each checked."""
    kept = {}
    for name, read in _DETAILS[kind].items():
        if name not in raw:
            continue
        value = read(raw[name])
        # A password box says it counts no characters.
        if value is not None or (name == "chars" and raw[name] is None):
            kept[name] = value
    return kept
