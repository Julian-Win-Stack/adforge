"""Each chat keeps the one status it had when a chat can carry several (migration 0062)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from chat.models import StaffNote


@pytest.mark.django_db(transaction=True)
def test_each_note_keeps_its_one_status() -> None:
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("chat", "0061_dev_note")])
        loader = MigrationExecutor(connection).loader
        old = loader.project_state(list(loader.applied_migrations)).apps
        sessions = old.get_model("chat", "Session").objects
        status = old.get_model("chat", "StaffStatus").objects.create(
            name="Waiting on shop", tone="teal", position=9
        )
        notes = old.get_model("chat", "StaffNote").objects
        with_status = notes.create(session=sessions.create(name="With"), status=status)
        notes.create(session=sessions.create(name="Without"), text="clasp")
    finally:
        MigrationExecutor(connection).migrate(latest)

    assert [one.name for one in StaffNote.objects.get(pk=with_status.pk).statuses.all()] == [
        "Waiting on shop"
    ]
    assert not StaffNote.objects.get(session__name="Without").statuses.exists()
