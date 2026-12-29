"""Export sessions to a folder, to import them into another deployment (#1394): every row that
belongs to them (session_copy.MODELS), with its original ids, and every file those rows name.

The folder holds:
- manifest.json: the format, the exporting code's commit if known, the applied migrations of
  every app whose tables are exported, the tables, each exported session (id, name, owner's
  email, folder name, rows per table, the file keys it names and those missing on disk), and
  the sessions refused with the reason.
- sessions/<session id>/<app.Model>.jsonl: the session's rows of one table, one JSON object
  per line, every column by its attribute name.
- files/<key>: every file a row names, under its file-store key.

The prototype deployment is exported without a new deploy, so this module stands alone and
uses only what main had at e5d5fb2: it also runs piped into the shell, told what to do by
environment variables:

    ADFORGE_EXPORT_TO=/folder ADFORGE_EXPORT_EMAIL=owner@shop.test \\
        python manage.py shell < chat/session_export.py

(ADFORGE_EXPORT_SESSIONS takes session ids, separated by commas, in place of the email.)"""

import datetime
import decimal
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.files.storage import default_storage
from django.db.migrations.recorder import MigrationRecorder

from chat import session_copy
from chat.models import Session

FORMAT = 1
# Rows are read this many at a time, so a long session's model calls never sit in memory at once.
EXPORT_CHUNK = 500
# A file key inside longer text: a name with one of these endings, standing on its own.
KEY_IN_TEXT = re.compile(
    r"(?<![\w./-])([\w][\w./-]*\.(?:png|jpe?g|webp|gif|mp4|mov|webm|wav|mp3|m4a|aac|html|json|"
    r"txt|pdf))(?![\w./-])",
    re.IGNORECASE,
)


def export(
    to: Path, *, email: str | None = None, session_ids: list[str] | None = None
) -> dict[str, Any]:
    """Write the sessions of the account with `email`, or those with `session_ids`, to the
    empty folder `to`; give the manifest written. A session still making something is
    refused with the reason, and the others exported."""
    to = Path(to)
    if to.exists() and any(to.iterdir()):
        raise ValueError(f"{to} isn't empty: export into a new folder.")
    chosen = _chosen(email, session_ids)
    labels = [model._meta.label for model in session_copy.MODELS]
    manifest: dict[str, Any] = {
        "format": FORMAT,
        "commit": _commit(),
        "made_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "migrations": applied_migrations(),
        "tables": labels,
        "sessions": [],
        "refused": [],
        "files": {},
    }
    to.mkdir(parents=True, exist_ok=True)
    known: dict[str, bool] = {}
    for session in chosen:
        why = session_copy.still_working(session)
        if why is not None:
            manifest["refused"].append({"id": str(session.pk), "name": session.name, "reason": why})
            continue
        manifest["sessions"].append(_written(session, to, known, manifest["files"]))
    (to / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return manifest


def _chosen(email: str | None, session_ids: list[str] | None) -> list[Session]:
    if bool(email) == bool(session_ids):
        raise ValueError("Name an account's email, or session ids: one of the two.")
    if email:
        return list(
            Session.objects.filter(owner__email__iexact=email, deleted_at__isnull=True).order_by(
                "created_at"
            )
        )
    for one in session_ids or []:
        try:
            uuid.UUID(one)
        except ValueError:
            raise ValueError(f"{one} isn't a session id.") from None
    found = {str(one.pk): one for one in Session.objects.filter(pk__in=session_ids or [])}
    missing = [one for one in session_ids or [] if one not in found]
    if missing:
        raise ValueError(f"No session with id {', '.join(missing)}.")
    return [found[one] for one in session_ids or []]


def _written(
    session: Session, to: Path, known: dict[str, bool], files: dict[str, list[str]]
) -> dict[str, Any]:
    """Write `session`'s rows and the files they name; give its manifest entry."""
    folder = to / "sessions" / str(session.pk)
    folder.mkdir(parents=True)
    named: set[str] = set()
    missing: set[str] = set()
    counts: dict[str, int] = {}
    rows = session_copy.rows_of(session)
    for model in session_copy.MODELS:
        pks = sorted(rows.get(model, ()))
        counts[model._meta.label] = len(pks)
        with (folder / f"{model._meta.label}.jsonl").open("w") as out:
            for start in range(0, len(pks), EXPORT_CHUNK):
                chunk = pks[start : start + EXPORT_CHUNK]
                for row in model._base_manager.filter(pk__in=chunk).order_by("pk"):
                    values = {
                        field.attname: field.value_from_object(row)
                        for field in model._meta.concrete_fields
                    }
                    for value in values.values():
                        _find_keys(value, known, named, missing)
                    out.write(json.dumps(values, default=_plain) + "\n")
    for key in sorted(named):
        if key not in files:
            target = to / "files" / key
            target.parent.mkdir(parents=True, exist_ok=True)
            with default_storage.open(key, "rb") as stored, target.open("wb") as copied:
                shutil.copyfileobj(stored, copied)
            files[key] = []
        files[key].append(str(session.pk))
    owner = session.owner
    return {
        "id": str(session.pk),
        "name": session.name,
        "owner_email": owner.email if owner is not None else None,
        # An account has another id on another deployment, so who sent a message goes by email.
        "senders": {
            str(pk): email
            for pk, email in session.messages.exclude(sent_by=None)
            .order_by()
            .values_list("sent_by", "sent_by__email")
            .distinct()
            if email
        },
        "folder": session.folder.name if session.folder is not None else None,
        "rows": counts,
        "files": sorted(named),
        "missing_files": sorted(missing),
    }


def _find_keys(value: Any, known: dict[str, bool], named: set[str], missing: set[str]) -> None:
    """Add every file-store key in `value` (text, or JSON at any depth) to `named`: a whole
    text that is a stored file, or a file's name standing alone inside longer text. A whole
    text that looks like a file's name but names no stored file goes to `missing`."""
    if isinstance(value, dict):
        for item in value.values():
            _find_keys(item, known, named, missing)
    elif isinstance(value, list):
        for item in value:
            _find_keys(item, known, named, missing)
    elif isinstance(value, str) and value:
        if _could_be_a_key(value):
            if _stored(value, known):
                named.add(value)
                return
            if KEY_IN_TEXT.fullmatch(value):
                missing.add(value)
                return
        for found in KEY_IN_TEXT.findall(value):
            if _stored(found, known):
                named.add(found)


def _could_be_a_key(text: str) -> bool:
    return (
        len(text) <= 500
        and not any(part.isspace() for part in text)
        and not text.startswith("/")
        and "://" not in text
        and ".." not in text.split("/")
    )


def _stored(key: str, known: dict[str, bool]) -> bool:
    """Whether `key` names a file in the store (not a folder)."""
    if key not in known:
        try:
            known[key] = os.path.isfile(default_storage.path(key))
        except Exception:  # a name the store refuses, such as one leaving its folder
            known[key] = False
    return known[key]


def _plain(value: Any) -> Any:
    """`value` as JSON can keep it, every digit kept: times in full ISO form."""
    if isinstance(value, datetime.datetime | datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, uuid.UUID | decimal.Decimal):
        return str(value)
    if isinstance(value, datetime.timedelta):
        return value.total_seconds()
    if isinstance(value, bytes | memoryview):
        return bytes(value).hex()
    raise TypeError(f"Can't export {type(value).__name__}")


def applied_migrations() -> dict[str, list[str]]:
    """The applied migrations of every app whose tables are exported, by app."""
    apps = sorted({model._meta.app_label for model in session_copy.MODELS})
    applied: dict[str, list[str]] = {app: [] for app in apps}
    for app, name in MigrationRecorder.Migration.objects.filter(app__in=apps).values_list(
        "app", "name"
    ):
        applied[app].append(name)
    return {app: sorted(names) for app, names in applied.items()}


def _commit() -> str | None:
    """The code's commit, when it can be found."""
    given = os.environ.get("GIT_COMMIT") or os.environ.get("SOURCE_COMMIT")
    if given:
        return given
    try:
        found = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(settings.BASE_DIR),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except Exception:  # no git here, as inside the deployment's image
        return None
    return found.stdout.strip() or None


def report(manifest: dict[str, Any]) -> str:
    """What was exported, in lines for the operator."""
    lines = [f"Exported {len(manifest['sessions'])} session(s), {len(manifest['files'])} file(s)."]
    for one in manifest["sessions"]:
        lines.append(f"- {one['name'] or 'Untitled'} ({one['id']}), owner {one['owner_email']}")
        for key in one["missing_files"]:
            lines.append(f"  missing on disk, not exported: {key}")
    for one in manifest["refused"]:
        lines.append(f"Refused {one['name'] or 'Untitled'} ({one['id']}): {one['reason']}")
    return "\n".join(lines)


def _from_environment() -> None:
    sessions = os.environ.get("ADFORGE_EXPORT_SESSIONS", "")
    manifest = export(
        Path(os.environ["ADFORGE_EXPORT_TO"]),
        email=os.environ.get("ADFORGE_EXPORT_EMAIL") or None,
        session_ids=[one.strip() for one in sessions.split(",") if one.strip()] or None,
    )
    print(report(manifest))


# Piped into `manage.py shell`, this file runs as code of the shell, not as this module.
if __name__ != "chat.session_export" and os.environ.get("ADFORGE_EXPORT_TO"):
    _from_environment()
