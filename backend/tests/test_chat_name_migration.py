"""Existing names survive the migration and the next choice of idea."""

from datetime import timedelta

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from rest_framework.test import APIClient

from agents import plan_card
from jobs.models import PlanCard

from .conftest import owners_back


@pytest.mark.django_db(transaction=True)
def test_the_next_idea_only_renames_an_eligible_older_chat(api: APIClient) -> None:
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("chat", "0037_message_first_reply")])
        loader = MigrationExecutor(connection).loader
        old = loader.project_state(list(loader.applied_migrations)).apps
        sessions = old.get_model("chat", "Session").objects
        messages = old.get_model("chat", "Message").objects
        chats = [
            sessions.create(name=name) for name in ("Plan a mug ad", "Plan a mug ad", "Copy of Mug")
        ]
        fresh, chosen_before, copy = chats
        for chat in chats:
            messages.create(session=chat, seq=1, role="user", text=chat.name)
        messages.filter(session=copy).update(created_at=copy.created_at - timedelta(days=1))
        product = old.get_model("jobs", "Product").objects.create(session=chosen_before)
        old.get_model("jobs", "Job").objects.create(
            session=chosen_before,
            product=product,
            chosen_plan={"idea": {"title": "Already taken", "seconds": 15}},
        )
    finally:
        MigrationExecutor(connection).migrate(latest)
    owners_back()

    new_idea = {
        "title": "A different idea",
        "kind": "Product in use",
        "seconds": 15,
        "opens": "Walk to the station.",
        "built_on": "Ease of carrying it.",
        "why": "Shows the use.",
    }
    for chat in chats:
        card = PlanCard.objects.create(
            session_id=chat.pk,
            card={
                "buy": "A commuter purchase.",
                "questions": [
                    {"key": "plan", "asks": "Which idea?", "pick": 0, "choices": [new_idea]},
                ],
            },
        )
        plan_card.answer(card, {"plan": 0})

    names = {session["id"]: session["name"] for session in api.get("/api/sessions/").json()}
    assert names[str(fresh.pk)] == "Plan a mug ad · A different idea"
    assert names[str(chosen_before.pk)] == "Plan a mug ad"
    assert names[str(copy.pk)] == "Copy of Mug"
