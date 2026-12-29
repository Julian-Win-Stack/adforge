"""Import sessions that chat/session_export.py wrote on another deployment (#1394).

Each session is read in as session_copy makes a copy: every integer id gets a new one, and
every link between its rows, by a field or by a row id kept inside JSON, is pointed at the new
rows. Sessions (and other rows with a UUID id) keep their id when it is free here, so saved
links keep working; a session whose id is already here was imported before and is skipped.
Each session's files are saved through the file store under moved/<session id>/<key>, so no key
can meet one this deployment's code will make later (as a key naming a step's row id), and
the store, which never overwrites, gives a new one if even that is taken. Every field and JSON
value that named the old key names the new one; a key the export lacks a file for is renamed
the same way, so it never names a file of another chat here. A row id inside JSON naming no
row of the session can name another chat's row here, so it is cleared and a notice kept.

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

from adforge import file_store
from jobs import notices

from . import session_export
from .models import Folder, Message, Session
from .session_copy import (
    CHUNK,
    IDS_IN_JSON,
    MODELS,
    Model,
    _copy_of,
    _id,
    _in_order,
    _late,
    _linked,
    _links,
    _replaced,
)
from .session_copy import (
    Path as JsonPath,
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
        for one in manifest["sessions"]:
            try:
                uuid.UUID(one["id"])
            except ValueError, TypeError:
                raise Refused(f"{one['id']!r} isn't a session id.") from None
        here = {
            str(pk)
            for pk in Session.objects.filter(
                pk__in=[one["id"] for one in manifest["sessions"]]
            ).values_list("pk", flat=True)
        }
        for one in manifest["sessions"]:
            for key in [*one["files"], *one["missing_files"]]:
                _inside(folder / "files", key)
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

    def absent(self, entry: dict[str, Any]) -> list[str]:
        """The keys `entry`'s rows name that the export holds no file for."""
        return sorted(
            {*entry["missing_files"]}
            | {key for key in entry["files"] if not (self.folder / "files" / key).is_file()}
        )

    def summary(self) -> str:
        """What the import brings in, by table, in lines for the operator."""
        rows: dict[str, int] = defaultdict(int)
        for one in self.sessions:
            for label, count in one["rows"].items():
                rows[label] += count
        files = {
            key
            for one in self.sessions
            for key in one["files"]
            if (self.folder / "files" / key).is_file()
        }
        size = sum((self.folder / "files" / key).stat().st_size for key in files)
        lines = [f"{len(self.sessions)} session(s) to import, {len(self.skipped)} already here."]
        for one in self.sessions:
            owner = self.owners[one["id"]]
            lines.append(
                f"- {one['name'] or 'Untitled'} ({one['id']}) to "
                f"{owner.email if owner is not None else 'no account'}"
                + (f", folder {one['folder']}" if one["folder"] else "")
            )
            for key in self.absent(one):
                lines.append(f"  no file in the export, named as a missing file here: {key}")
        for one in self.skipped:
            lines.append(f"Skipped {one['name'] or 'Untitled'} ({one['id']}): already here.")
        lines += [f"  {label}: {count}" for label, count in rows.items() if count]
        lines.append(f"{len(files)} file(s), {size} bytes.")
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
    if manifest.get("tables") != tables:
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
    ours = session_export.applied_migrations()
    lines = []
    for app in sorted(ours):
        given = set(theirs.get(app, []))
        lines += [f"{app}: only in the export: {name}" for name in sorted(given - set(ours[app]))]
        lines += [f"{app}: only here: {name}" for name in sorted(set(ours[app]) - given)]
    return lines


def run(planned: Plan) -> list[Session]:
    """Import what `planned` holds; give the sessions made. All or nothing."""
    saved: list[str] = []
    try:
        changers: dict[str, Callable[[Any], Any]] = {}
        for one in planned.sessions:
            moved = f"moved/{one['id']}"
            keys: dict[str, str] = {key: f"{moved}/missing/{key}" for key in planned.absent(one)}
            for key in one["files"]:
                if key not in keys:
                    source = _inside(planned.folder / "files", key)
                    keys[key] = file_store.save_file(f"{moved}/{key}", source)
                    saved.append(keys[key])
            changers[one["id"]] = _key_changer(keys)
        with transaction.atomic():
            return [_imported(planned, one, changers[one["id"]]) for one in planned.sessions]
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
    senders = _senders(entry)
    new: dict[Model, dict[Any, Any]] = defaultdict(dict)
    left: dict[Model, dict[Any, dict[str, Any]]] = defaultdict(dict)
    for model in _in_order():
        for chunk in _read(folder / f"{model._meta.label}.jsonl", model, change_keys):
            made = [_made(row, new) for row in chunk]
            copies = [copy for copy, _ in made]
            _keep_free_uuids(model, chunk, copies)
            for copy in copies:
                if isinstance(copy, Message):
                    copy.sent_by = senders.get(copy.sent_by_id)
            if model is Session:
                _settled(copies[0], planned.owners[entry["id"]], entry["folder"])
            model._base_manager.bulk_create(copies)
            for copy, waiting in made:
                if waiting:
                    left[model][copy.pk] = waiting
            for row, made_row in zip(chunk, copies, strict=True):
                new[model][row.pk] = made_row.pk
            _times_kept(model, chunk, copies)
    cleared = _relink(new, left)
    session = Session.objects.get(pk=new[Session][uuid.UUID(entry["id"])])
    if cleared:
        notices.record(
            session,
            notices.IMPORT_CLEARED_OLD_IDS,
            "The import cleared row ids that named no row of the session it moved, as they "
            f"could name another chat's rows here: {', '.join(sorted(set(cleared)))}.",
            Message.Level.INFO,
        )
    return session


def _senders(entry: dict[str, Any]) -> dict[int | None, User]:
    """The account here of each one that sent a message there, by its id there. One with no account
    here is left out: its messages then say nobody sent them, as older ones do."""
    found = {
        int(there): User.objects.filter(email__iexact=email).order_by("pk").first()
        for there, email in entry.get("senders", {}).items()
    }
    return {there: account for there, account in found.items() if account}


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
    """`row`'s new row, unsaved, made as session_copy makes a copy's; and each link to a row
    not imported yet, left blank, with the old id it names, for _relink."""
    made = _copy_of(row, new)
    model = type(row)
    waiting = {
        field.attname: getattr(row, field.attname)
        for field in _links(model)
        if _late(model, field)
        and getattr(made, field.attname) is None
        and getattr(row, field.attname) is not None
    }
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
    """The imported session belongs to `owner` here, in their top-level folder named
    `folder`, idle."""
    assert isinstance(session, Session)
    session.owner = owner
    session.folder = None
    if folder is not None:
        found = Folder.objects.filter(owner=owner, parent=None, name__iexact=folder).first()
        session.folder = found or Folder.objects.create(name=folder, owner=owner)
    session.producer_running = False
    session.producer_seen_at = None
    session.producer_copy = None
    session.producer_beat_at = None


def _relink(
    new: dict[Model, dict[Any, Any]], left: dict[Model, dict[Any, dict[str, Any]]]
) -> list[str]:
    """Point the links left blank, and the row ids inside JSON, at the imported rows. Clears
    each row id inside JSON that names no row of the session, as here it could name another
    chat's row, and gives them as "table.field: id"."""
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
                    value = _cleared_or_moved(
                        getattr(row, name), IDS_IN_JSON[(model, name)], new, outside
                    )
                    setattr(row, name, value)
                changed.append(row)
            model._base_manager.bulk_update(
                changed, [field.attname for field in late] + json_fields
            )
    return outside


def _cleared_or_moved(
    value: Any,
    paths: list[tuple[JsonPath, Model]],
    new: dict[Model, dict[Any, Any]],
    outside: list[str],
) -> Any:
    """`value` with each row id at `paths` pointed at the imported row, kept in the same form,
    or cleared when it names no row of the session, noted in `outside`."""
    for path, target in paths:

        def changed(old: Any, target: Model = target, path: JsonPath = path) -> Any:
            found = new[target].get(_id(old))
            if found is None:
                outside.append(f"{target._meta.label} {'.'.join(path)}: {old}")
                return None
            return str(found) if isinstance(old, str) else found

        value = _replaced(value, path, changed)
    return value
