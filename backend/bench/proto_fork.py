"""PROTOTYPE product-fault fix test harness (never merged): fork a saved chat in the bench
database, send the shop owner's messages to the copy as the chat API takes them, and let the
Producer and its steps run here (bench/continue_from_ideas.py's in-process worker), filming
off unless asked. Every message the Producer wrote, every tool call with its arguments and
answer, and every picture made are written to the run folder.

    uv run python -m bench.proto_fork <spec.json> <out folder>

spec: {"session": id, "label": str, "times": 1, "film": false,
       "messages": [{"text": str, "attach_from_seq": int?}], "answer_questions": 2}"""

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "adforge.settings")
django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.models import Q  # noqa: E402
from django.test import override_settings  # noqa: E402
from django.utils import timezone  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from adforge import file_store  # noqa: E402
from agents.models import SystemNote, ToolCall  # noqa: E402
from bench import continue_from_ideas as cfi  # noqa: E402
from chat import session_copy  # noqa: E402
from chat.models import Attachment, Message, Session  # noqa: E402
from gateway.models import ModelCall  # noqa: E402
from jobs.models import ProducedItem  # noqa: E402

GO_ON = "Go with your own pick."


def _send(copy: Session, text: str, files: list[tuple[str, bytes]]) -> None:
    client = APIClient()
    client.force_authenticate(user=copy.owner)
    data: dict[str, Any] = {"text": text}
    if files:
        data["photos"] = [SimpleUploadedFile(name, body) for name, body in files]
    response = client.post(
        f"/api/sessions/{copy.pk}/messages/", data, format="multipart" if files else "json"
    )
    if response.status_code >= 300:
        raise RuntimeError(f"send refused {response.status_code}: {response.content[:300]!r}")


def _attachments(copy: Session, seq: int) -> list[tuple[str, bytes]]:
    found = []
    for each in Attachment.objects.filter(message__session=copy, message__seq=seq).order_by("pk"):
        if each.kind == Attachment.Kind.PICTURE and each.file:
            found.append((Path(each.file).name, file_store.read(each.file)))
    return found


def _asked(copy: Session, since: Any) -> bool:
    last = (
        copy.messages.filter(created_at__gte=since)
        .exclude(text="")
        .order_by("-seq")
        .first()
    )
    return last is not None and last.role == Message.Role.AGENT and "?" in last.text[-300:]


def one_try(spec: dict[str, Any], number: int, out: Path) -> dict[str, Any]:
    saved = Session.objects.get(pk=spec["session"])
    started = timezone.now()
    copy = session_copy.copy(saved)
    folder = out / f"try-{number}"
    (folder / "pictures").mkdir(parents=True, exist_ok=True)
    worker = cfi._Worker()
    error = ""
    try:
        with worker.taking_the_work():
            for message in spec["messages"]:
                files = (
                    _attachments(copy, message["attach_from_seq"])
                    if message.get("attach_from_seq")
                    else []
                )
                sent_at = timezone.now()
                _send(Session.objects.get(pk=copy.pk), message["text"], files)
                worker.run_until_quiet()
                for _ in range(spec.get("answer_questions", 2)):
                    if not _asked(Session.objects.get(pk=copy.pk), sent_at):
                        break
                    sent_at = timezone.now()
                    _send(Session.objects.get(pk=copy.pk), GO_ON, [])
                    worker.run_until_quiet()
    except Exception as failed:  # the try's record says why
        error = repr(failed)
    _write(copy, started, folder, error)
    cost = _cost(copy, started)
    cfi._let_go(cfi._Try(number, copy, started), keep=True)
    return {"try": number, "copy": str(copy.pk), "error": error, **cost}


def _cost(copy: Session, since: Any) -> dict[str, float]:
    claude = other = 0.0
    for call in ModelCall.objects.filter(
        Q(session=copy) | Q(job__session=copy), created_at__gte=since
    ).distinct():
        cost = float(call.cost_usd or 0)
        if call.provider == "anthropic" or call.model.startswith("claude"):
            claude += cost
        else:
            other += cost
    return {"claude": round(claude, 3), "other": round(other, 3)}


def _write(copy: Session, since: Any, folder: Path, error: str) -> None:
    events: list[tuple[Any, str]] = []
    for message in copy.messages.filter(created_at__gte=since).order_by("seq"):
        events.append((message.created_at, f"## {message.role} message {message.seq}\n{message.text}"))
    for call in ToolCall.objects.filter(session=copy, created_at__gte=since).order_by("pk"):
        arguments = json.dumps(call.arguments, indent=1, ensure_ascii=False)
        events.append(
            (
                call.created_at,
                f"## tool {call.tool} ({call.agent}) answer={call.answer}\n```json\n{arguments}\n```"
                f"\nRESULT:\n{call.result}",
            )
        )
    for note in SystemNote.objects.filter(session=copy, created_at__gte=since).order_by("pk"):
        events.append((note.created_at, f"## system note {note.kind}\n{note.text}"))
    lines = [f"error: {error}"] if error else []
    for _, text in sorted(events, key=lambda pair: pair[0]):
        lines.append(text)
    (folder / "transcript.md").write_text("\n\n".join(lines))
    pictures = []
    for picture in (
        ProducedItem.objects.filter(job__session=copy, kind__in=cfi.PICTURES, created_at__gte=since)
        .select_related("job", "scene")
        .order_by("created_at", "pk")
    ):
        name = f"ad{picture.job.number}-s{picture.scene.number if picture.scene else 0}-{picture.kind}-{picture.pk}.png"
        try:
            (folder / "pictures" / name).write_bytes(file_store.read(picture.file))
        except Exception as failed:
            name += f" (unreadable: {failed})"
        pictures.append(
            {
                "file": name,
                "check": (picture.ruling or {}).get("status"),
                "start_from": ((picture.sent or {}).get("form") or {}).get("start_from"),
                "prompt": picture.text,
            }
        )
    (folder / "pictures.json").write_text(json.dumps(pictures, indent=1, ensure_ascii=False))


def main() -> None:
    spec = json.loads(Path(sys.argv[1]).read_text())
    out = Path(sys.argv[2]) / spec["label"]
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    def run(number: int) -> dict[str, Any]:
        try:
            return one_try(spec, number, out)
        finally:
            connection.close()

    with override_settings(
        STOP_BEFORE_FILMING=not spec.get("film", False),
        ALLOWED_HOSTS=["*"],
        ONE_AD_AT_A_TIME=False,
    ):
        with ThreadPoolExecutor(max_workers=spec.get("times", 1)) as pool:
            results = list(pool.map(run, range(1, spec.get("times", 1) + 1)))
    summary = {"spec": spec, "seconds": round(time.monotonic() - started), "tries": results}
    (out / "run.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    print(json.dumps(summary)[:2000])


if __name__ == "__main__":
    main()
