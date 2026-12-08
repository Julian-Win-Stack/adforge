"""Import sessions that chat/session_export.py wrote on another deployment (#1394).

Each session is read in as session_copy makes a copy: every integer id gets a new one, and
every link between its rows, by a field or by a row id kept inside JSON, is pointed at the new
rows. Sessions (and other rows with a UUID id) keep their id when it is free here, so saved
links keep working; a session whose id is already here was imported before and is skipped.
Files are saved through the file store, which never overwrites: a key already taken here gets
a new one, and every field and JSON value that named the old key names the new one.

Nothing is written unless every check passes: the export's tables have the same shape as
here (the same applied migrations), and every owner has an account here. The rows go in one
transaction; files saved by an import that then fails are removed again."""

import json
import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from django.contrib.auth.models import User
from django.db import models, transaction
from django.db.migrations.recorder import MigrationRecorder

from adforge import file_store

from . import session_export
from .models import Folder, Session
from .session_copy import (
    CHUNK,
    IDS_IN_JSON,
    MODELS,
    Model,
    _in_order,
    _late,
    _linked,
    _links,
    _remapped,
    _target,
)


class Refused(Exception):
    """The import can't go ahead, and nothing was written: why, in plain words."""


class Plan:
    """What an import would do: the sessions it brings in, those it skips, and the files."""

    def __init__(self, folder: Path, manifest: dict[str, Any], owner: User | None) -> None:
        self.folder = folder
        self.manifest = manifest
        self.owners: dict[str, User | None] = {}
        self.sessions: list[dict[str, Any]] = []
        self.skipped: list[dict[str, Any]] = []
        missing: set[str] = set()
        here = {
            str(pk)
            for pk in Session.objects.filter(
                pk__in=[one["id"] for one in manifest["sessions"]]
            ).values_list("pk", flat=True)
        }
        for one in manifest["sessions"]:
            if one["id"] in here:
                self.skipped.append(one)
                continue
            self.sessions.append(one)
            if owner is not None:
                self.owners[one["id"]] = owner
            elif one["owner_email"] is None:
                self.owners[one["id"]] = None
            else:
                found = User.objects.filter(email__iexact=one["owner_email"]).order_by("pk").first()
                if found is None:
                    missing.add(one["owner_email"])
                self.owners[one["id"]] = found
        if missing:
            raise Refused(
                f"No account here has the email {', '.join(sorted(missing))}. Invite it first, "
                "or give the sessions to an account with --owner."
            )

    @property
    def files(self) -> list[str]:
        return sorted({key for one in self.sessions for key in one["files"]})

    def summary(self) -> str:
        """What the import brings in, by table, in lines for the operator."""
        rows: dict[str, int] = defaultdict(int)
        for one in self.sessions:
            for label, count in one["rows"].items():
                rows[label] += count
        size = sum((self.folder / "files" / key).stat().st_size for key in self.files)
        lines = [f"{len(self.sessions)} session(s) to import, {len(self.skipped)} already here."]
        for one in self.sessions:
            owner = self.owners[one["id"]]
            lines.append(
                f"- {one['name'] or 'Untitled'} ({one['id']}) to "
                f"{owner.email if owner is not None else 'no account'}"
                + (f", folder {one['folder']}" if one["folder"] else "")
            )
            for key in one["missing_files"]:
                lines.append(f"  missing in the export: {key}")
        for one in self.skipped:
            lines.append(f"Skipped {one['name'] or 'Untitled'} ({one['id']}): already here.")
        lines += [f"  {label}: {count}" for label, count in rows.items() if count]
        lines.append(f"{len(self.files)} file(s), {size} bytes.")
        return "\n".join(lines)


def plan(folder: Path, *, owner_email: str | None = None) -> Plan:
    """Check the export in `folder` against this deployment; give what an import would do.
    Raises Refused, having written nothing, when it can't go ahead."""
    folder = Path(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    if manifest.get("format") != session_export.FORMAT:
        raise Refused(
            f"The export's format is {manifest.get('format')}, not {session_export.FORMAT}."
        )
    tables = [model._meta.label for model in MODELS]
    if manifest["tables"] != tables:
        raise Refused(
            "The export's tables differ from this deployment's: "
            f"{sorted(set(manifest['tables']) ^ set(tables))}."
        )
    differences = _migration_differences(manifest["migrations"])
    if differences:
        raise Refused(
            "The export's tables are of another shape than this deployment's; migrations "
            "applied on only one side:\n" + "\n".join(differences)
        )
    owner = None
    if owner_email:
        owner = User.objects.filter(email__iexact=owner_email).order_by("pk").first()
        if owner is None:
            raise Refused(f"No account here has the email {owner_email}.")
    return Plan(folder, manifest, owner)


def _migration_differences(theirs: dict[str, list[str]]) -> list[str]:
    exported = sorted({model._meta.app_label for model in MODELS})
    ours: dict[str, set[str]] = {app: set() for app in exported}
    for app, name in MigrationRecorder.Migration.objects.filter(app__in=exported).values_list(
        "app", "name"
    ):
        ours[app].add(name)
    lines = []
    for app in exported:
        given = set(theirs.get(app, []))
        lines += [f"{app}: only in the export: {name}" for name in sorted(given - ours[app])]
        lines += [f"{app}: only here: {name}" for name in sorted(ours[app] - given)]
    return lines


def run(planned: Plan) -> list[Session]:
    """Import what `planned` holds; give the sessions made. All or nothing."""
    saved: list[str] = []
    try:
        keys: dict[str, str] = {}
        for key in planned.files:
            source = _inside(planned.folder / "files", key)
            if not source.is_file():
                continue
            made = file_store.save_file(key, source)
            saved.append(made)
            if made != key:
                keys[key] = made
        with transaction.atomic():
            return [_imported(planned, one, _key_changer(keys)) for one in planned.sessions]
    except BaseException:
        for key in saved:
            file_store.delete(key)
        raise


def _inside(folder: Path, key: str) -> Path:
    """The export's copy of file `key`, never a path outside `folder`."""
    path = (folder / key).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise Refused(f"The file key {key} leaves the export's files folder.")
    return path


def _key_changer(keys: dict[str, str]) -> Callable[[Any], Any]:
    """Name each file by the key it was saved under here, wherever a text or JSON value at any
    depth names its old key: as the whole text, or standing alone inside longer text."""
    if not keys:
        return lambda value: value
    standing = re.compile(
        r"(?<![\w./-])("
        + "|".join(re.escape(key) for key in sorted(keys, key=len, reverse=True))
        + r")(?![\w./-])"
    )

    def changed(value: Any) -> Any:
        if isinstance(value, dict):
            return {name: changed(item) for name, item in value.items()}
        if isinstance(value, list):
            return [changed(item) for item in value]
        if isinstance(value, str):
            if value in keys:
                return keys[value]
            return standing.sub(lambda found: keys[found.group(1)], value)
        return value

    return changed


def _imported(planned: Plan, entry: dict[str, Any], change_keys: Callable[[Any], Any]) -> Session:
    folder = planned.folder / "sessions" / entry["id"]
    new: dict[Model, dict[Any, Any]] = defaultdict(dict)
    left: dict[Model, dict[Any, dict[str, Any]]] = defaultdict(dict)
    for model in _in_order():
        for chunk in _read(folder / f"{model._meta.label}.jsonl", model, change_keys):
            made = [_made(row, new) for row in chunk]
            copies = [copy for copy, _ in made]
            _keep_free_uuids(model, chunk, copies)
            if model is Session:
                _settled(copies[0], planned.owners[entry["id"]], entry["folder"])
            model._base_manager.bulk_create(copies)
            for copy, waiting in made:
                if waiting:
                    left[model][copy.pk] = waiting
            for row, made_row in zip(chunk, copies, strict=True):
                new[model][row.pk] = made_row.pk
            _times_kept(model, chunk, copies)
    _relink(new, left)
    return Session.objects.get(pk=new[Session][uuid.UUID(entry["id"])])


def _read(
    path: Path, model: Model, change_keys: Callable[[Any], Any]
) -> Iterator[list[models.Model]]:
    """The rows in `path`, as unsaved rows of `model` with their exported ids, CHUNK at a
    time, each file key renamed to the one it has here."""
    fields = {field.attname: field for field in model._meta.concrete_fields}
    chunk: list[models.Model] = []
    with path.open() as lines:
        for line in lines:
            values = json.loads(line)
            row = model()
            for name, value in values.items():
                field = fields[name]
                if isinstance(field, models.JSONField):
                    setattr(row, name, change_keys(value))
                elif value is None:
                    setattr(row, name, None)
                else:
                    setattr(row, name, change_keys(field.to_python(value)))
            chunk.append(row)
            if len(chunk) == CHUNK:
                yield chunk
                chunk = []
    if chunk:
        yield chunk


def _made(
    row: models.Model, new: dict[Model, dict[Any, Any]]
) -> tuple[models.Model, dict[str, Any]]:
    """`row`'s new row, unsaved: a new id, each link to a row already imported pointed at it;
    and each link to a row not imported yet, left blank, with the old id it names, for
    _relink."""
    model = type(row)
    made = model()
    waiting: dict[str, Any] = {}
    for field in model._meta.concrete_fields:
        value = getattr(row, field.attname)
        if field.primary_key:
            value = uuid.uuid4() if isinstance(field, models.UUIDField) else None
        elif field in _links(model):
            if _late(model, field) and value not in new[_target(field)]:
                if value is not None:
                    waiting[field.attname] = value
                value = None
            else:
                value = _linked(field, value, new)
        setattr(made, field.attname, value)
    return made, waiting


def _times_kept(model: Model, rows: list[models.Model], copies: list[models.Model]) -> None:
    """Put back the times saving set to now, so imported rows keep their order and times."""
    stamped = [
        field.attname
        for field in model._meta.concrete_fields
        if getattr(field, "auto_now_add", False) or getattr(field, "auto_now", False)
    ]
    if not stamped:
        return
    for row, made in zip(rows, copies, strict=True):
        for name in stamped:
            setattr(made, name, getattr(row, name))
    model._base_manager.bulk_update(copies, stamped)


def _keep_free_uuids(model: Model, rows: list[models.Model], copies: list[models.Model]) -> None:
    """A row with a UUID id keeps it when no row here has it, so saved links keep working."""
    if not isinstance(model._meta.pk, models.UUIDField):
        return
    taken = set(
        model._base_manager.filter(pk__in=[row.pk for row in rows]).values_list("pk", flat=True)
    )
    for row, made in zip(rows, copies, strict=True):
        if row.pk not in taken:
            made.pk = row.pk


def _settled(session: models.Model, owner: User | None, folder: str | None) -> None:
    """The imported session belongs to `owner` here, in their folder named `folder`, idle."""
    assert isinstance(session, Session)
    session.owner = owner
    session.folder = None
    if folder is not None:
        found = Folder.objects.filter(owner=owner, name__iexact=folder).first()
        session.folder = found or Folder.objects.create(name=folder, owner=owner)
    session.producer_running = False
    session.producer_seen_at = None
    session.producer_copy = None
    session.producer_beat_at = None


def _relink(
    new: dict[Model, dict[Any, Any]], left: dict[Model, dict[Any, dict[str, Any]]]
) -> list[str]:
    """Point the links left blank, and the row ids inside JSON, at the imported rows. Gives
    each row id inside JSON that names no row of the session, kept as it was."""
    outside: list[str] = []
    for model in MODELS:
        late = [field for field in _links(model) if _late(model, field)]
        json_fields = [name for owner, name in IDS_IN_JSON if owner is model]
        if not late and not json_fields:
            continue
        made_pks = sorted(new[model].values(), key=str)
        for start in range(0, len(made_pks), CHUNK):
            rows = model._base_manager.filter(pk__in=made_pks[start : start + CHUNK]).only(
                "pk", *(field.attname for field in late), *json_fields
            )
            changed = []
            for row in rows:
                waiting = left[model].get(row.pk, {})
                for field in late:
                    if field.attname in waiting:
                        setattr(row, field.attname, _linked(field, waiting[field.attname], new))
                for name in json_fields:
                    value = _remapped(getattr(row, name), IDS_IN_JSON[(model, name)], new, outside)
                    setattr(row, name, value)
                changed.append(row)
            model._base_manager.bulk_update(
                changed, [field.attname for field in late] + json_fields
            )
    return outside
