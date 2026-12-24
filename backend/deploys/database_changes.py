"""Which waiting database changes the code already running can live with, so a deploy knows
whether the new version may start beside the old one (spec #2062, decision 15).

Each change is judged by the SQL Django would run for it, never by the operation's name. The
SQL is only collected, inside a read-only transaction. Only statements known to be harmless
pass: anything else, and anything this can't read, is not safe."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from django.db import connection, transaction
from django.db.migrations import Migration, RunPython, RunSQL, SeparateDatabaseAndState
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.operations.base import Operation
from django.db.migrations.state import ProjectState

UNREAD = "has a database step this check can't read"

_TEXT = re.compile(r"'(?:[^']|'')*'")
_NAME = r'"([^"]+)"'
_ALTER_TABLE = re.compile(rf"ALTER TABLE {_NAME} (.+)", re.DOTALL)
# Django joins changes to one column with a comma; a type's own comma is never followed by this.
_NEXT_ACTION = re.compile(r", (?=ALTER COLUMN )")
# An index on plain columns. One on an expression can refuse a value the running code saves.
_PLAIN_INDEX = re.compile(
    rf"CREATE INDEX {_NAME} ON {_NAME}(?: USING \w+)? "
    r"\(\"[^\"]+\"(?: \w+)*(?:, \"[^\"]+\"(?: \w+)*)*\)"
)
_HARMLESS = re.compile(
    r"ALTER INDEX |COMMENT ON |SET CONSTRAINTS "
    # Django's own filling of empty cells, only ever beside a SET NOT NULL, which is judged.
    r"|UPDATE "
)


@dataclass(frozen=True)
class Verdict:
    name: str
    """The app and the change, like chat.0062_staff_note_statuses."""
    reasons: tuple[str, ...]
    """Why the running code can't live with it. Empty when it can."""

    @property
    def safe(self) -> bool:
        return not self.reasons


def waiting() -> tuple[list[Migration], ProjectState]:
    """The changes this database has not applied, in order, and the models as they are in it."""
    loader = (executor := MigrationExecutor(connection)).loader
    loader.check_consistent_history(connection)
    plan = executor.migration_plan(loader.graph.leaf_nodes())
    applied = [node for node in loader.applied_migrations if node in loader.graph.nodes]
    return [change for change, _ in plan], loader.project_state(applied)


def judge(changes: Sequence[Migration], state: ProjectState) -> list[Verdict]:
    """Each change beside code that runs on `state`, given the changes before it."""
    state = state.clone()
    known = _Known()
    verdicts = []
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
        for change in changes:
            after = change.mutate_state(state)
            reasons = _reasons(change, state, known)
            verdicts.append(Verdict(f"{change.app_label}.{change.name}", tuple(reasons)))
            state = after
    return verdicts


@dataclass
class _Known:
    """What the changes so far have added, which the running code has never heard of."""

    tables: set[str] = field(default_factory=set)
    required: dict[tuple[str, str], bool] = field(default_factory=dict)
    """Each column added to an existing table, and whether it must have a value."""
    dropped: set[str] = field(default_factory=set)
    """Rules dropped by the change being judged."""


def _reasons(change: Migration, state: ProjectState, known: _Known) -> list[str]:
    reasons: list[str] = []
    collected: list[str] = []
    known.dropped.clear()
    try:
        with connection.schema_editor(collect_sql=True, atomic=change.atomic) as editor:
            # Filled as the steps are read, and by the editor's exit.
            collected = editor.collected_sql
            for step, before, after in _steps(change.operations, change.app_label, state):
                if isinstance(step, RunPython):
                    continue
                if isinstance(step, RunSQL):
                    reasons.append("runs raw SQL, which this check can't read")
                elif not type(step).__module__.startswith("django.db.migrations.operations."):
                    # Asking one of our own for its SQL could run it.
                    reasons.append(f"has a step this check can't read ({type(step).__name__})")
                else:
                    step.database_forwards(change.app_label, editor, before, after)
    except Exception as error:
        # Only the kind of error: its text could quote data.
        reasons.append(f"couldn't be read ({type(error).__name__})")
    for sql in collected:
        # A default's own words must not read as SQL.
        for statement in _TEXT.sub("''", sql).split(";"):
            if statement.strip():
                reasons.extend(_judge_statement(statement.strip(), known))
    return list(dict.fromkeys(reasons))


def _steps(
    operations: Iterable[Operation], app: str, state: ProjectState
) -> Iterable[tuple[Operation, ProjectState, ProjectState]]:
    """Each step with the models before and after it, the ones wrapped in a
    SeparateDatabaseAndState included."""
    for operation in operations:
        after = state.clone()
        operation.state_forwards(app, after)
        if isinstance(operation, SeparateDatabaseAndState):
            yield from _steps(operation.database_operations, app, state)
        else:
            yield operation, state, after
        state = after


def _judge_statement(sql: str, known: _Known) -> list[str]:
    if made := re.match(rf"CREATE TABLE {_NAME} ", sql):
        known.tables.add(made[1])
        return []
    if gone := re.match(rf"DROP TABLE {_NAME}", sql):
        return [] if gone[1] in known.tables else [f"drops the table {gone[1]}"]
    if index := re.match(rf"CREATE UNIQUE INDEX {_NAME} ON {_NAME}", sql):
        if index[2] in known.tables:
            return []
        return [f"adds the unique index {index[1]} to the existing table {index[2]}"]
    if index := re.match(rf"CREATE INDEX {_NAME} ON {_NAME}", sql):
        if index[2] in known.tables or _PLAIN_INDEX.match(sql):
            return []
        return [f"adds the index {index[1]}, worked out from values, to the table {index[2]}"]
    if index := re.match(rf"DROP INDEX (?:IF EXISTS )?{_NAME}", sql):
        return _drops_rule(index[1])
    if altered := _ALTER_TABLE.fullmatch(sql):
        table, actions = altered[1], altered[2]
        if table in known.tables:
            if renamed := re.fullmatch(rf"RENAME TO {_NAME}", actions):
                known.tables.add(renamed[1])
            return []
        return [
            reason
            for action in _NEXT_ACTION.split(actions)
            for reason in _judge_action(table, action, known)
        ]
    return [] if _HARMLESS.match(sql) else [UNREAD]


def _judge_action(table: str, action: str, known: _Known) -> list[str]:
    """One change to a table the running code uses."""
    if action.startswith("RENAME TO "):
        return [f"renames the table {table}"]
    if added := re.match(rf"ADD CONSTRAINT {_NAME} (UNIQUE|CHECK|FOREIGN KEY|PRIMARY KEY)", action):
        put_back = added[2] == "FOREIGN KEY" and added[1] in known.dropped
        if put_back and " ON DELETE " not in action and not _acts_on_delete(added[1]):
            # Django drops a link's rule and puts the same one back when the link may be empty.
            return []
        return [f"adds the rule {added[1]} ({added[2].lower()}) to the existing table {table}"]
    if dropped := re.fullmatch(rf"DROP CONSTRAINT {_NAME}", action):
        known.dropped.add(dropped[1])
        return _drops_rule(dropped[1])
    named = re.match(rf"(\w+ COLUMN) {_NAME} ?(.*)", action, re.DOTALL)
    if named is None:
        return [UNREAD]
    what, column, rest = named[1], f"{table}.{named[2]}", named[3]
    no_default = f"adds the required column {column} without a default kept in the database"
    if what == "RENAME COLUMN":
        return [f"renames the column {column}"]
    if what == "DROP COLUMN":
        return [f"drops the column {column}"]
    if what == "ADD COLUMN":
        required = " NOT NULL" in rest
        known.required[table, named[2]] = required
        # A CHECK here is the column's own (a number that can't be negative), so it asks
        # nothing of code that never writes the column.
        reasons = [no_default] if required and " DEFAULT " not in rest else []
        if " GENERATED " in rest:
            # Worked out on every save, the running code's too, and it can refuse one.
            reasons = [f"adds the column {column}, which the database works out on every save"]
        if re.search(r" (UNIQUE|PRIMARY KEY)\b", rest):
            reasons.append(f"adds the unique column {column} to an existing table")
        return reasons
    if what == "ALTER COLUMN":
        if rest.startswith("TYPE "):
            return [f"changes the type of {column}"]
        if rest == "SET NOT NULL":
            # Dropping the default that filled the empty cells then says nothing new.
            known.required[table, named[2]] = False
            return [f"makes the existing column {column} required"]
        if rest == "DROP NOT NULL" or rest.startswith("SET DEFAULT "):
            return []
        if rest == "DROP DEFAULT":
            added_required = known.required.get((table, named[2]))
            if added_required is None:
                return [f"drops the default the database keeps for {column}"]
            return [no_default] if added_required else []
    return [UNREAD]


def _drops_rule(name: str) -> list[str]:
    """Losing a unique rule breaks a running save that names it (ON CONFLICT). Losing any
    other rule or index only loosens."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT indrelid::regclass::text FROM pg_index"
            " WHERE indisunique AND indexrelid = to_regclass(%s)",
            [connection.ops.quote_name(name)],
        )
        unique = cursor.fetchone()
    return [f"drops a unique rule on {unique[0]}"] if unique else []


def _acts_on_delete(name: str) -> bool:
    """Whether the database itself clears or deletes linked rows, which code may rely on."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM pg_constraint"
            " WHERE conname = %s AND contype = 'f' AND confdeltype <> 'a'",
            [name],
        )
        return cursor.fetchone() is not None
