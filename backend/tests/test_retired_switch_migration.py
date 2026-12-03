"""Retiring the per-chat switch keeps its column one release, so older code still reads chats."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from chat.models import Session

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_new_chat_reads_as_one_agent_to_the_code_before_the_switch_was_retired() -> None:
    session = Session.objects.create()

    with connection.cursor() as cursor:
        cursor.execute("SELECT one_agent FROM chat_session WHERE id = %s", [session.pk])
        assert cursor.fetchone() == (True,)

    before = [("chat", "0040_merge_picture_progress_and_chat_switch")]
    executor = MigrationExecutor(connection)
    try:
        executor.migrate(before)
        old = executor.loader.project_state(before).apps.get_model("chat", "Session")
        assert old.objects.get(pk=session.pk).one_agent is True
        assert old.objects.create().one_agent is False
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())
