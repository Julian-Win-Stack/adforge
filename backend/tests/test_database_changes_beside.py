"""Which database changes the code already running can live with (deploys/database_changes.py),
one small made-up change each. A safe one is then really applied, and the running code's save
must still work."""

from collections.abc import Callable
from io import StringIO
from typing import Any

import pytest
from django.apps.registry import Apps
from django.core.management import call_command
from django.db import OperationalError, connection, migrations, models, transaction
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.operations.base import Operation
from django.db.migrations.state import ProjectState
from django.db.models.functions import Lower

from deploys import database_changes
from deploys.database_changes import judge

pytestmark = pytest.mark.django_db

ID = ("id", models.BigAutoField(primary_key=True))


def _change(name: str, *operations: Operation, app: str = "madeup") -> migrations.Migration:
    kind = type("Migration", (migrations.Migration,), {"operations": list(operations)})
    change: migrations.Migration = kind(name, app)
    return change


def _apply(change: migrations.Migration, state: ProjectState) -> ProjectState:
    with connection.schema_editor() as editor:
        return change.apply(state, editor)


@pytest.fixture
def running() -> ProjectState:
    """The database the running code uses: one table with a row in it."""
    state = _apply(
        _change(
            "0001_start",
            migrations.CreateModel("Owner", [ID]),
            migrations.CreateModel(
                "Shop",
                [
                    ID,
                    ("owner", models.ForeignKey("Owner", models.CASCADE)),
                    ("name", models.CharField(max_length=20, unique=True)),
                    ("city", models.CharField(max_length=20, null=True)),
                    ("ads", models.IntegerField(default=0)),
                ],
                options={
                    "constraints": [
                        models.CheckConstraint(condition=models.Q(ads__gte=0), name="ads_real")
                    ],
                    "indexes": [models.Index(fields=["ads"], name="shop_ads")],
                },
            ),
        ),
        ProjectState(),
    )
    _save(state, "first")
    return state


def _save(state: ProjectState, name: str) -> None:
    owner = state.apps.get_model("madeup", "Owner").objects.create()
    state.apps.get_model("madeup", "Shop").objects.create(name=name, owner=owner)
    connection.check_constraints()  # Postgres changes no table that has links left to check


def _never(apps: Apps, editor: BaseDatabaseSchemaEditor) -> None:
    raise AssertionError("the check ran a change")


def _nothing(apps: Apps, editor: BaseDatabaseSchemaEditor) -> None:
    pass


class _OwnKind(Operation):
    """An operation of our own, which the check has no way to read."""

    def state_forwards(self, app_label: str, state: ProjectState) -> None:
        pass

    def database_forwards(self, *args: Any) -> None:
        raise AssertionError("the check ran a change")


def _new_table(name: str = "Order") -> migrations.CreateModel:
    return migrations.CreateModel(
        name,
        [
            ID,
            ("code", models.CharField(max_length=5, unique=True)),
            ("note", models.CharField(max_length=5, null=True)),
            ("shop", models.ForeignKey("madeup.Shop", models.CASCADE)),
        ],
    )


NOT_SAFE: dict[str, tuple[Operation, list[str]]] = {
    "drops a table": (migrations.DeleteModel("Shop"), ["drops the table madeup_shop"]),
    "renames a table": (
        migrations.RenameModel("Shop", "Store"),
        ["renames the table madeup_shop"],
    ),
    "drops a column": (
        migrations.RemoveField("Shop", "city"),
        ["drops the column madeup_shop.city"],
    ),
    "renames a column": (
        migrations.RenameField("Shop", "city", "town"),
        ["renames the column madeup_shop.city"],
    ),
    "renames a column by its field's setting": (
        migrations.AlterField(
            "Shop", "city", models.CharField(max_length=20, null=True, db_column="town")
        ),
        ["renames the column madeup_shop.city"],
    ),
    "changes a column's type": (
        migrations.AlterField("Shop", "ads", models.TextField(default="")),
        ["changes the type of madeup_shop.ads"],
    ),
    "links an existing column to a table": (
        migrations.AlterField(
            "Shop", "ads", models.ForeignKey("Owner", models.CASCADE, db_column="ads")
        ),
        [
            "changes the type of madeup_shop.ads",
            "adds the rule madeup_shop_ads_09d4d004_fk_madeup_owner_id (foreign key)"
            " to the existing table madeup_shop",
        ],
    ),
    "makes a column required": (
        migrations.AlterField("Shop", "city", models.CharField(max_length=20)),
        ["makes the existing column madeup_shop.city required"],
    ),
    "makes a column required, filling the empty ones": (
        migrations.AlterField("Shop", "city", models.CharField(max_length=20, default="")),
        ["makes the existing column madeup_shop.city required"],
    ),
    "changes a type and makes it required at once": (
        migrations.AlterField("Shop", "city", models.TextField(default="")),
        [
            "changes the type of madeup_shop.city",
            "makes the existing column madeup_shop.city required",
        ],
    ),
    "adds a required column whose default is dropped": (
        migrations.AddField("Shop", "plan", models.CharField(max_length=9, default="free")),
        ["adds the required column madeup_shop.plan without a default kept in the database"],
    ),
    "adds a required column with no default": (
        migrations.AddField("Shop", "plan", models.IntegerField()),
        ["adds the required column madeup_shop.plan without a default kept in the database"],
    ),
    "adds a unique constraint": (
        migrations.AddConstraint("Shop", models.UniqueConstraint(fields=["city"], name="one")),
        ["adds the rule one (unique) to the existing table madeup_shop"],
    ),
    "adds a unique constraint that is an index": (
        migrations.AddConstraint("Shop", models.UniqueConstraint(Lower("city"), name="one")),
        ["adds the unique index one to the existing table madeup_shop"],
    ),
    "adds a unique column": (
        migrations.AddField("Shop", "code", models.CharField(max_length=9, null=True, unique=True)),
        ["adds the unique column madeup_shop.code to an existing table"],
    ),
    "adds a check constraint": (
        migrations.AddConstraint(
            "Shop", models.CheckConstraint(condition=models.Q(ads__lt=9), name="few")
        ),
        ["adds the rule few (check) to the existing table madeup_shop"],
    ),
    "adds an index worked out from values": (
        migrations.AddIndex("Shop", models.Index(Lower("city"), name="by_low")),
        ["adds the index by_low, worked out from values, to the table madeup_shop"],
    ),
    "adds a column the database works out": (
        migrations.AddField(
            "Shop",
            "low",
            models.GeneratedField(
                expression=Lower("name"),
                output_field=models.CharField(max_length=6),
                db_persist=True,
            ),
        ),
        ["adds the column madeup_shop.low, which the database works out on every save"],
    ),
    "changes what the database does on a delete": (
        migrations.AlterField("Shop", "owner", models.ForeignKey("Owner", models.DB_CASCADE)),
        [
            "adds the rule madeup_shop_owner_id_538ef1e1_fk_madeup_owner_id (foreign key)"
            " to the existing table madeup_shop"
        ],
    ),
    "drops a unique constraint": (
        # The running code may save with ON CONFLICT on it, as activity/recording.py does.
        migrations.AlterField("Shop", "name", models.CharField(max_length=20)),
        ["drops a unique rule on madeup_shop"],
    ),
    "raw SQL": (migrations.RunSQL("SELECT 1"), ["runs raw SQL, which this check can't read"]),
    "raw SQL inside another operation": (
        migrations.SeparateDatabaseAndState([migrations.RunSQL("SELECT 1")]),
        ["runs raw SQL, which this check can't read"],
    ),
    "a drop inside another operation": (
        migrations.SeparateDatabaseAndState([migrations.RemoveField("Shop", "city")]),
        ["drops the column madeup_shop.city"],
    ),
    "an operation of our own": (_OwnKind(), ["has a step this check can't read (_OwnKind)"]),
}


@pytest.mark.parametrize("case", NOT_SAFE)
def test_a_change_the_running_code_cant_live_with_is_not_safe(
    running: ProjectState, case: str
) -> None:
    operation, reasons = NOT_SAFE[case]

    [verdict] = judge([_change("0002_next", operation)], running)

    assert verdict.name == "madeup.0002_next"
    assert not verdict.safe
    assert list(verdict.reasons) == reasons


SAFE: dict[str, list[Operation]] = {
    "adds a table, with rules of its own": [
        _new_table(),
        migrations.AddConstraint("Order", models.UniqueConstraint(fields=["note"], name="one")),
        migrations.AddField("Order", "size", models.IntegerField(default=1)),
        migrations.AlterField("Order", "note", models.TextField(default="")),
        migrations.RenameModel("Order", "Sale"),
        migrations.RemoveField("Sale", "size"),
    ],
    "adds a many-to-many": [migrations.AddField("Shop", "near", models.ManyToManyField("Shop"))],
    "adds an empty column": [
        migrations.AddField("Shop", "plan", models.CharField(max_length=9, null=True))
    ],
    "adds an empty column with a default in Python": [
        migrations.AddField("Shop", "plan", models.CharField(max_length=9, null=True, default="a"))
    ],
    "adds an empty link to another table": [
        migrations.AddField("Shop", "parent", models.ForeignKey("Shop", models.CASCADE, null=True))
    ],
    "adds an empty number that can't be negative": [
        migrations.AddField("Shop", "left", models.PositiveIntegerField(null=True))
    ],
    "adds a required column whose default is kept": [
        migrations.AddField(
            "Shop",
            "plan",
            models.CharField(max_length=60, default="x", db_default="it's; NOT NULL, UNIQUE"),
        )
    ],
    "keeps a default for an existing column": [
        migrations.AlterField("Shop", "ads", models.IntegerField(default=0, db_default=0))
    ],
    "lets a column be empty": [
        migrations.AlterField("Shop", "ads", models.IntegerField(default=0, null=True))
    ],
    "lets a link be empty": [
        migrations.AlterField(
            "Shop", "owner", models.ForeignKey("Owner", models.CASCADE, null=True)
        )
    ],
    "adds an index": [
        migrations.AddIndex("Shop", models.Index(fields=["city", "-ads"], name="by_city")),
        migrations.AddField(
            "Shop", "tag", models.CharField(max_length=9, null=True, db_index=True)
        ),
    ],
    "drops an index": [migrations.RemoveIndex("Shop", "shop_ads")],
    "drops a check": [migrations.RemoveConstraint("Shop", "ads_real")],
    "changes only help text and choices": [
        migrations.AlterField(
            "Shop",
            "city",
            models.CharField(max_length=20, null=True, help_text="Where", choices=[("a", "A")]),
        )
    ],
    "changes data in Python": [migrations.RunPython(_nothing)],
    "changes nothing": [],
}


@pytest.mark.parametrize("case", SAFE)
def test_a_safe_change_leaves_the_running_code_working(running: ProjectState, case: str) -> None:
    change = _change("0002_next", *SAFE[case])

    [verdict] = judge([change], running)

    assert verdict.reasons == ()
    assert verdict.safe
    _apply(change, running.clone())
    _save(running, "second")


@pytest.mark.parametrize(
    "sql",
    [
        'CREATE SEQUENCE "x"',
        'ALTER TABLE "madeup_shop" ENABLE ROW LEVEL SECURITY',
        'ALTER TABLE "madeup_shop" ALTER COLUMN "ads" DROP IDENTITY',
    ],
)
def test_a_statement_it_doesnt_know_is_not_safe(running: ProjectState, sql: str) -> None:
    def unknown(app: str, editor: BaseDatabaseSchemaEditor, *states: ProjectState) -> None:
        editor.execute(sql)

    step = migrations.AlterModelOptions("Shop", {})
    step.database_forwards = unknown  # type: ignore[method-assign, assignment]

    [verdict] = judge([_change("0002_next", step)], running)

    assert verdict.reasons == (database_changes.UNREAD,)


# Each needs a change before it: what that does, then what is judged, then why it isn't safe.
AFTER_ANOTHER: dict[str, tuple[Operation, Operation, list[str]]] = {
    "drops a kept default": (
        migrations.AlterField("Shop", "ads", models.IntegerField(db_default=0)),
        migrations.AlterField("Shop", "ads", models.IntegerField()),
        ["drops the default the database keeps for madeup_shop.ads"],
    ),
    "drops a unique constraint that is an index": (
        migrations.AddConstraint("Shop", models.UniqueConstraint(Lower("city"), name="one")),
        migrations.RemoveConstraint("Shop", "one"),
        ["drops a unique rule on madeup_shop"],
    ),
    "stops the database deleting linked rows": (
        migrations.AlterField("Shop", "owner", models.ForeignKey("Owner", models.DB_CASCADE)),
        migrations.AlterField("Shop", "owner", models.ForeignKey("Owner", models.CASCADE)),
        [
            "adds the rule madeup_shop_owner_id_538ef1e1_fk_madeup_owner_id (foreign key)"
            " to the existing table madeup_shop"
        ],
    ),
}


@pytest.mark.parametrize("case", AFTER_ANOTHER)
def test_dropping_what_the_running_code_relies_on_is_not_safe(
    running: ProjectState, case: str
) -> None:
    first, then, reasons = AFTER_ANOTHER[case]
    state = _apply(_change("0002_first", first), running)

    [verdict] = judge([_change("0003_then", then)], state)

    assert list(verdict.reasons) == reasons


def test_a_link_rule_dropped_by_one_change_and_added_by_the_next_is_not_safe(
    running: ProjectState,
) -> None:
    loose = models.ForeignKey("Owner", models.CASCADE, db_constraint=False)
    firm = models.ForeignKey("Owner", models.CASCADE)

    verdicts = judge(
        [
            _change("0002_loose", migrations.AlterField("Shop", "owner", loose)),
            _change("0003_firm", migrations.AlterField("Shop", "owner", firm)),
        ],
        running,
    )

    assert [verdict.safe for verdict in verdicts] == [True, False]


def test_a_later_change_is_judged_with_the_ones_before_it(running: ProjectState) -> None:
    verdicts = judge(
        [
            _change("0002_table", _new_table()),
            _change(
                "0003_empty", migrations.AddField("Shop", "left", models.IntegerField(null=True))
            ),
            _change("0004_on_new", migrations.RemoveField("Order", "note")),
            _change("0005_required", migrations.AlterField("Shop", "left", models.IntegerField())),
            _change("0006_gone", migrations.DeleteModel("Order")),
        ],
        running,
    )

    assert [verdict.safe for verdict in verdicts] == [True, True, True, False, True]


def test_judging_runs_no_change_and_writes_nothing(running: ProjectState) -> None:
    [verdict] = judge(
        [
            _change(
                "0002_next",
                migrations.RunPython(_never),
                migrations.SeparateDatabaseAndState([migrations.RunPython(_never)]),
                migrations.AddField("Shop", "plan", models.IntegerField(null=True)),
            )
        ],
        running,
    )

    assert verdict.safe
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(cursor, "madeup_shop")
    assert [column.name for column in columns] == ["id", "owner_id", "name", "city", "ads"]
    _save(running, "second")  # the read-only spell ended with the check


def test_a_step_that_fails_while_read_is_not_safe_and_the_next_is_still_judged(
    running: ProjectState,
) -> None:
    def writes(self: object, *args: Any) -> None:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM madeup_shop")

    broken = migrations.AlterModelOptions("Shop", {})
    broken.database_forwards = writes  # type: ignore[method-assign, assignment]

    verdicts = judge(
        [
            _change("0002_broken", broken),
            _change("0003_drop", migrations.RemoveField("Shop", "city")),
        ],
        running,
    )

    assert verdicts[0].reasons == ("couldn't be read (InternalError)",)
    assert verdicts[1].reasons == ("drops the column madeup_shop.city",)


def _check(monkeypatch: pytest.MonkeyPatch, *changes: migrations.Migration) -> tuple[int, str]:
    monkeypatch.setattr(database_changes, "waiting", lambda: (list(changes), ProjectState()))
    return _run()


def _run() -> tuple[int, str]:
    out = StringIO()
    try:
        call_command("check_database_changes", stdout=out)
    except SystemExit as stop:
        assert isinstance(stop.code, int)
        return stop.code, out.getvalue()
    return 0, out.getvalue()


def test_the_command_says_so_when_there_is_nothing_to_apply() -> None:
    assert _run() == (0, "No database changes to apply.\n")


def test_the_command_names_every_change_and_its_exit_status_says_whether_all_are_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adds = _change("0002_adds", migrations.CreateModel("Shop", [ID]))
    raw = _change("0003_raw", migrations.RunSQL("SELECT 'secret'"))

    assert _check(monkeypatch, adds) == (
        0,
        "Safe beside the running code: madeup.0002_adds\n"
        "Database changes to apply: 1. Not safe: 0.\n",
    )
    assert _check(monkeypatch, adds, raw) == (
        1,
        "Safe beside the running code: madeup.0002_adds\n"
        "Not safe beside the running code: madeup.0003_raw: "
        "runs raw SQL, which this check can't read\n"
        "Database changes to apply: 2. Not safe: 1.\n",
    )


def test_a_database_that_cant_be_asked_is_neither_and_its_address_is_not_printed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def down() -> Callable[[], None]:
        raise OperationalError('connection to server at "db.internal" failed')

    monkeypatch.setattr(database_changes, "waiting", down)

    assert _run() == (2, "Couldn't check the database changes (OperationalError).\n")


def test_the_changes_waiting_are_the_ones_this_database_has_not_applied() -> None:
    with connection.cursor() as cursor, transaction.atomic():
        cursor.execute("SELECT name FROM django_migrations WHERE app = 'activity' ORDER BY id")
        *_, last = [row[0] for row in cursor.fetchall()]
        cursor.execute("DELETE FROM django_migrations WHERE app = 'activity' AND name = %s", [last])

    changes, state = database_changes.waiting()

    assert [(change.app_label, change.name) for change in changes] == [("activity", last)]
    assert ("chat", "session") in state.models
