"""A migration that lands after a set was saved (test_bench_sets): it runs on the loaded chats,
as a migration on main runs on a deployed database's rows."""

from typing import Any

from django.db import migrations
from django.db.models import F, Value
from django.db.models.functions import Concat

MARK = " (moved on)"


def moved_on(apps: Any, schema_editor: Any) -> None:
    apps.get_model("chat", "Session").objects.update(name=Concat(F("name"), Value(MARK)))


class Migration(migrations.Migration):
    dependencies = [("chat", "__latest__")]
    operations = [migrations.RunPython(moved_on, migrations.RunPython.noop)]
