"""The run folder every bench command writes (spec #1590): `<out>/<label>/run.json`, and the
pictures in `pictures/` or the clips in `clips/`. It is the one contract between the bench's
commands, so each one writes it through here.

run.json holds: label, command (resend, redo, continue, custom), session, ad, scene, what,
commit (the git commit and whether the tree was dirty), times, cost_usd, seconds, and items:
one per try, each with file (its path in the folder, or null when it failed), kind (picture
or clip), check (product_same: pass, fail or not asked, and the check's reason),
same_as_saved (true, false or "not compared") with differences, and error (or null); a
joined ad's try also has seconds (its length) and played (each scene's start and end).
`bench_continue` keeps every picture a try made, each an item naming its try_number, ad,
scene and what; a try that stopped short adds an item with no file and its error. It also
writes cost_split (claude, other)."""

import io
import json
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, Literal

import PIL.Image
from django.conf import settings

from gateway.call_observer import use_call_observer
from gateway.models import ModelCall
from gateway.types import Handoff

RUN_FILE = "run.json"
NOT_ASKED: Final = "not asked"
NOT_COMPARED: Final = "not compared"

Kind = Literal["picture", "clip"]
Verdict = Literal["pass", "fail", "not asked"]


@dataclass
class Check:
    """The picture check's answer on whether the product looks the same as in its photos."""

    product_same: Verdict = NOT_ASKED
    reason: str = ""


@dataclass
class Item:
    """One try of a run."""

    file: str | None
    kind: Kind
    check: Check = field(default_factory=Check)
    same_as_saved: bool | Literal["not compared"] = NOT_COMPARED
    differences: list[str] = field(default_factory=list)
    error: str | None = None
    # A joined ad's length, and where each scene plays in it: {"scene", "start", "end"} in
    # seconds, one per cut, in order. Only a join (bench_redo --what join) sets them.
    seconds: float | None = None
    played: list[dict[str, Any]] = field(default_factory=list)
    # Where a run keeps several pictures a try (bench_continue): which try, ad and scene made
    # it, and what it is (picture or end-picture).
    try_number: int | None = None
    ad: int | None = None
    scene: int | None = None
    what: str | None = None


@dataclass
class Run:
    label: str
    command: Literal["resend", "redo", "continue", "custom"]
    session: str
    ad: int | None
    scene: int | None
    what: str
    commit: dict[str, Any]
    times: int
    cost_usd: float
    seconds: float
    items: list[Item]
    # The cost split into Claude and every other paid service, where the command splits it.
    cost_split: dict[str, float] | None = None


def new_folder(out: Path, label: str) -> Path:
    """The folder of a run labelled `label` under `out`, made now. A label already used there
    is refused, so a run never mixes with an older one."""
    if not label or "/" in label or label in {".", ".."}:
        raise ValueError(f"{label!r} can't name a run folder.")
    folder = out / label
    if folder.exists() and any(folder.iterdir()):
        raise ValueError(f"{folder} already holds a run: choose another label or folder.")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def keep_picture(folder: Path, number: int, data: bytes) -> str:
    """Keep try `number`'s picture as pictures/NN.<its format>; its path in the folder."""
    with PIL.Image.open(io.BytesIO(data)) as picture:
        extension = (picture.format or "png").lower().replace("jpeg", "jpg")
    relative = f"pictures/{number:02d}.{extension}"
    (folder / "pictures").mkdir(exist_ok=True)
    (folder / relative).write_bytes(data)
    return relative


def keep_clip(folder: Path, number: int, data: bytes) -> str:
    """Keep try `number`'s clip as clips/NN.mp4; its path in the folder."""
    relative = f"clips/{number:02d}.mp4"
    (folder / "clips").mkdir(exist_ok=True)
    (folder / relative).write_bytes(data)
    return relative


def write(folder: Path, run: Run) -> None:
    (folder / RUN_FILE).write_text(json.dumps(asdict(run), indent=2) + "\n")


def read(folder: Path) -> Run:
    """The run kept in `folder`."""
    kept = json.loads((folder / RUN_FILE).read_text())
    items = [
        Item(**{**item, "check": Check(**(item.get("check") or {}))}) for item in kept["items"]
    ]
    return Run(**{**kept, "items": items})


def commit() -> dict[str, Any]:
    """The commit the checked-out code is on, and whether it has changes not committed."""
    repo = Path(settings.BASE_DIR).parent
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
        ).stdout.strip()
        changed = subprocess.run(
            ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
        ).stdout.strip()
    except OSError, subprocess.CalledProcessError:
        return {"sha": "unknown", "dirty": None}
    return {"sha": sha, "dirty": bool(changed)}


class CallsMade:
    """Every model call recorded while watching, from any thread: a run's cost is theirs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[ModelCall] = []

    @contextmanager
    def attempt(self, purpose: str, model: str, provider: str, handoff: Handoff) -> Iterator[None]:
        yield

    def recorded(self, call: ModelCall) -> None:
        with self._lock:
            self.calls.append(call)

    @contextmanager
    def watching(self) -> Iterator[None]:
        """Watch the calls made in this thread inside the block."""
        with use_call_observer(self):
            yield

    def cost_usd(self) -> float:
        return float(sum((call.cost_usd or Decimal(0) for call in self.calls), Decimal(0)))
