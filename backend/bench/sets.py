"""Sets of saved chats for the test bench (spec #1590, ticket #1591).

A set is a folder that keeps chosen chats loadable for weeks, while migrations keep landing on
main. An export (chat/session_export.py) can't do that: importing one is refused as soon as
the two databases' migrations differ (chat/session_import.py:_migration_differences). So a set
keeps the rows as the database held them, table by table at that moment's shape, and loading
does what a deploy does to a database: it brings the empty local database to the set's
migrations, puts the rows in, and runs `migrate`.

The folder holds:
- manifest.json: the format, when and from which commit it was saved, every applied migration
  by app, each table's columns and row count, the chats (id, name, whether it waits at an open
  Ideas card), whether clips were kept, and the files left out.
- rows/<table>.copy.gz: the table's rows in Postgres COPY text form, compressed.
- files/<key>: every file the rows name, under its file-store key.

The rows are every row each chat has (session_copy.rows_of), and every row those link to that
it needs to load, such as the chat's owner's account and folder."""

import datetime
import gzip
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from psycopg import sql

from adforge import file_store
from agents import plan_card
from chat import session_copy, session_export
from chat.models import Session

FORMAT = 1
VIDEO_ENDINGS = (".mp4", ".mov", ".webm")
# Rows are read this many at a time when looking for the files they name.
CHUNK = 500

Model = type[models.Model]


class Refused(Exception):
    """The set can't be saved or loaded: why, in plain words. Every refusal comes before
    anything is written."""


@dataclass(frozen=True)
class Loaded:
    id: str
    name: str


def save(
    folder: Path, session_ids: list[str], *, clips: bool = True, while_working: bool = False
) -> dict[str, Any]:
    """Write the chats with `session_ids` as a set in the new folder `folder`; give the
    manifest. A chat still working is refused, and nothing written, unless `while_working`:
    then every row is read in one snapshot and the manifest lists the chats that were
    working. Without `clips`, video files are left out."""
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise Refused(f"{folder} isn't empty: save a set into a new folder.")
    with transaction.atomic():
        if while_working:
            _one_snapshot()
        return _save(folder, _chosen(session_ids), clips=clips, while_working=while_working)


def _one_snapshot() -> None:
    """Make every read of the open transaction see the database as at its first read, so
    rows a working chat writes meanwhile can't leave the set half old, half new."""
    with connection.cursor() as cursor:
        if connection.in_atomic_block and len(connection.savepoint_ids) == 0:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")


def _save(
    folder: Path, sessions: list[Session], *, clips: bool, while_working: bool
) -> dict[str, Any]:
    working: list[str] = []
    for session in sessions:
        why = session_copy.still_working(session)
        if why is None:
            continue
        if not while_working:
            raise Refused(f"{session.name or 'Untitled'} ({session.pk}) is still working: {why}")
        working.append(str(session.pk))
    tables = _tables(_needed_rows(sessions))
    (folder / "rows").mkdir(parents=True)
    written: dict[str, Any] = {}
    named: set[str] = set()
    for table, (model, pks) in sorted(tables.items()):
        columns = _columns(table)
        _write_rows(folder / "rows" / f"{table}.copy.gz", table, model, pks, columns)
        written[table] = {"columns": columns, "rows": len(pks)}
        named |= _files_named(model, pks)
    left_out = sorted(key for key in named if not clips and key.lower().endswith(VIDEO_ENDINGS))
    kept = sorted(named - set(left_out))
    # A working chat can name a file it hasn't finished writing yet.
    missing = [key for key in kept if while_working and not file_store.exists(key)]
    kept = [key for key in kept if key not in missing]
    for key in kept:
        target = folder / "files" / key
        target.parent.mkdir(parents=True, exist_ok=True)
        file_store.copy_to(key, target)
    manifest: dict[str, Any] = {
        "format": FORMAT,
        "made_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "commit": session_export._commit(),
        "migrations": _applied(),
        "sessions": [
            {
                "id": str(session.pk),
                "name": session.name,
                "waits_at_ideas_card": plan_card.open_card(session) is not None,
            }
            for session in sessions
        ],
        "tables": written,
        "files": len(kept),
        "clips": clips,
        "left_out_files": left_out,
        "working": working,
        "missing_files": missing,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return manifest


def saved_report(manifest: dict[str, Any], folder: Path) -> str:
    """What was saved, in lines for the developer."""
    rows = sum(table["rows"] for table in manifest["tables"].values())
    lines = [
        f"Saved {len(manifest['sessions'])} chat(s) to {folder}: {rows} rows, "
        f"{manifest['files']} file(s)"
        + (
            "."
            if manifest["clips"]
            else f", without clips ({len(manifest['left_out_files'])} video file(s) left out)."
        )
    ]
    for one in manifest["sessions"]:
        waits = ", waits at its Ideas card" if one["waits_at_ideas_card"] else ""
        lines.append(f"{one['id']}  {one['name'] or 'Untitled'}{waits}")
    return "\n".join(lines)


def load(folder: Path) -> list[Loaded]:
    """Load the set in `folder` into the local database and file store; then run `migrate`.
    The database must hold no chat and no account, as a fresh bench database: when it is at
    other migrations than the set, every table is dropped and made again up to the set's."""
    folder = Path(folder)
    manifest_path = folder / "manifest.json"
    if not manifest_path.is_file():
        raise Refused(f"{folder} holds no saved set: manifest.json is missing.")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("format") != FORMAT:
        raise Refused(f"The set's format is {manifest.get('format')}, not {FORMAT}.")
    held = [
        f"{count} {what}"
        for count, what in (
            (Session.objects.count(), "chat(s)"),
            (User.objects.count(), "account(s)"),
        )
        if count
    ]
    if held:
        raise Refused(
            f"The local database already holds {' and '.join(held)}. Load a set into an empty "
            "bench database, as scripts/bench/setup.sh makes."
        )
    files = _files_to_load(folder / "files")
    saved = {(app, name) for app, names in manifest["migrations"].items() for name in names}
    if saved != set(_pairs(_applied())):
        _at_saved_migrations(saved)
    filled = [table for table in manifest["tables"] if _has_rows(table)]
    if filled:
        raise Refused(
            f"The local database already has rows in {', '.join(filled)}. Load a set into an "
            "empty bench database, as scripts/bench/setup.sh makes."
        )
    for key, path in files:
        if not file_store.exists(key):
            file_store.save_file(key, path)
    with transaction.atomic():
        for table, kept in manifest["tables"].items():
            _read_rows(folder / "rows" / f"{table}.copy.gz", table, kept["columns"])
        _sequences_moved_past(list(manifest["tables"]))
    ContentType.objects.clear_cache()
    try:
        call_command("migrate", verbosity=0)
    except Exception as failed:
        raise RuntimeError(
            "The set's rows were loaded, but migrating them forward failed; the database is "
            "left at the set's migrations. Fix the migration, then run `migrate`."
        ) from failed
    return [Loaded(one["id"], one["name"]) for one in manifest["sessions"]]


def _chosen(session_ids: list[str]) -> list[Session]:
    if not session_ids:
        raise Refused("Name at least one chat with --session.")
    try:
        found = {str(one.pk): one for one in Session.objects.filter(pk__in=session_ids)}
    except Exception:  # an id that isn't a UUID
        raise Refused(f"Not every one of {', '.join(session_ids)} is a chat's id.") from None
    missing = [one for one in session_ids if one not in found]
    if missing:
        raise Refused(f"No chat with id {', '.join(missing)}.")
    return [found[one] for one in dict.fromkeys(session_ids)]


def _needed_rows(sessions: list[Session]) -> dict[Model, set[Any]]:
    """Every row of the chats, and every row one of them links to, until none is missing."""
    found: dict[Model, set[Any]] = defaultdict(set)
    for session in sessions:
        for model, pks in session_copy.rows_of(session).items():
            found[model] |= pks
    grew = True
    while grew:
        grew = False
        for model in list(found):
            for field in model._meta.concrete_fields:
                if not field.is_relation or not found[model]:
                    continue
                target = field.related_model
                assert isinstance(target, type)
                to = field.target_field.attname  # type: ignore[attr-defined]
                linked = set(
                    model._base_manager.filter(pk__in=found[model])
                    .exclude(**{f"{field.attname}__isnull": True})
                    .values_list(field.attname, flat=True)
                )
                more = set(
                    target._base_manager.filter(**{f"{to}__in": linked})
                    .exclude(pk__in=found[target])
                    .values_list("pk", flat=True)
                )
                if more:
                    found[target] |= more
                    grew = True
    return {model: pks for model, pks in found.items() if pks}


def _tables(rows: dict[Model, set[Any]]) -> dict[str, tuple[Model, set[Any]]]:
    tables: dict[str, tuple[Model, set[Any]]] = {}
    for model, pks in rows.items():
        table = model._meta.db_table
        if table in tables:
            tables[table][1].update(pks)
        else:
            tables[table] = (model, set(pks))
    return tables


def _columns(table: str) -> list[str]:
    """The table's columns as the database has them now."""
    with connection.cursor() as cursor:
        return [
            column.name for column in connection.introspection.get_table_description(cursor, table)
        ]


def _write_rows(path: Path, table: str, model: Model, pks: set[Any], columns: list[str]) -> None:
    key = model._meta.pk.column
    assert key is not None
    query = sql.SQL("COPY (SELECT {} FROM {} WHERE {} = ANY(%s) ORDER BY {}) TO STDOUT").format(
        sql.SQL(", ").join(sql.Identifier(column) for column in columns),
        sql.Identifier(table),
        sql.Identifier(key),
        sql.Identifier(key),
    )
    with connection.cursor() as cursor, gzip.open(path, "wb") as out:
        with cursor.cursor.copy(query, (sorted(pks),)) as copied:
            for data in copied:
                out.write(data)


def _read_rows(path: Path, table: str, columns: list[str]) -> None:
    query = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(sql.Identifier(column) for column in columns)
    )
    with connection.cursor() as cursor, gzip.open(path, "rb") as given:
        with cursor.cursor.copy(query) as copying:
            while data := given.read(1 << 20):
                copying.write(data)


def _files_named(model: Model, pks: set[Any]) -> set[str]:
    """Every stored file a row names, found as an export finds them."""
    named: set[str] = set()
    known: dict[str, bool] = {}
    names = [field.attname for field in model._meta.concrete_fields]
    ordered = sorted(pks)
    for start in range(0, len(ordered), CHUNK):
        for values in model._base_manager.filter(pk__in=ordered[start : start + CHUNK]).values_list(
            *names
        ):
            session_export._find_keys(list(values), known, named, set())
    return named


def _files_to_load(files: Path) -> list[tuple[str, Path]]:
    """Each file of the set with its key. A key the file store already holds with other bytes
    is refused, as the loaded rows would name the wrong file."""
    found: list[tuple[str, Path]] = []
    if not files.is_dir():
        return found
    for path in sorted(files.rglob("*")):
        if not path.is_file():
            continue
        key = path.relative_to(files).as_posix()
        if file_store.exists(key):
            if file_store.read(key) != path.read_bytes():
                raise Refused(
                    f"The file store already holds {key} with other bytes; load the set into "
                    "an empty file store (MEDIA_ROOT)."
                )
        found.append((key, path))
    return found


def _applied() -> dict[str, list[str]]:
    applied: dict[str, list[str]] = defaultdict(list)
    for app, name in MigrationRecorder.Migration.objects.values_list("app", "name"):
        applied[app].append(name)
    return {app: sorted(names) for app, names in sorted(applied.items())}


def _pairs(applied: dict[str, list[str]]) -> list[tuple[str, str]]:
    return [(app, name) for app, names in applied.items() for name in names]


def _at_saved_migrations(saved: set[tuple[str, str]]) -> None:
    """Rebuild the database from nothing up to exactly the set's migrations, so its tables
    have the shape the set's rows were saved in."""
    graph = MigrationLoader(None, ignore_no_migrations=True).graph
    unknown = sorted(f"{app}.{name}" for app, name in saved if (app, name) not in graph.nodes)
    if unknown:
        raise Refused(
            "The set was saved with migrations this code doesn't have, so it can't be loaded "
            f"with this code: {', '.join(unknown)}."
        )
    with connection.cursor() as cursor:
        tables = connection.introspection.table_names(cursor)
        if tables:
            cursor.execute(
                "DROP TABLE "
                + ", ".join(connection.ops.quote_name(table) for table in tables)
                + " CASCADE"
            )
    leaves = [
        node for node in saved if not any(child in saved for child in graph.node_map[node].children)
    ]
    MigrationExecutor(connection).migrate(sorted(leaves))


def _has_rows(table: str) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT EXISTS (SELECT 1 FROM {connection.ops.quote_name(table)})")
        found = cursor.fetchone()
    return bool(found and found[0])


def _sequences_moved_past(tables: list[str]) -> None:
    """Move each loaded table's id counter past its highest id, so new rows get free ids."""
    with connection.cursor() as cursor:
        for table in tables:
            cursor.execute(
                "SELECT attname, pg_get_serial_sequence(%s, attname) FROM pg_attribute "
                "WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped",
                [connection.ops.quote_name(table), connection.ops.quote_name(table)],
            )
            for column, sequence in cursor.fetchall():
                if sequence is None:
                    continue
                quoted = connection.ops.quote_name(column)
                cursor.execute(
                    f"SELECT setval(%s, COALESCE(MAX({quoted}), 1), MAX({quoted}) IS NOT NULL) "
                    f"FROM {connection.ops.quote_name(table)}",
                    [sequence],
                )
