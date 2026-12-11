"""The bench's copies of a saved chat: made with the app's own copy (chat/session_copy.py), so
a test never changes the saved chat, and deleted again once the run is written.

The app never deletes a chat's rows (a chat is only marked deleted, and its model calls are
protected so its cost always adds up), so the bench deletes a copy itself: every row of the
copy, found as the copy found them and in every other table that links to them (a picture's
progress line, which a copy doesn't carry over, links to the copy's messages), in one
transaction."""

from collections import defaultdict
from typing import Any

from django.apps import apps
from django.db import connection, models, transaction

from chat.models import Session


def delete(copy: Session) -> None:
    """Delete the copy and every row it holds, files left in the store (other copies and the
    saved chat name the same files). Its links are checked once all its rows are gone, so the
    order the rows go in doesn't matter."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")
        rows = every_row_of(copy)
        for model, pks in rows.items():
            for many in model._meta.local_many_to_many:
                through: type[models.Model] = many.remote_field.through  # type: ignore[assignment]
                if through in rows:
                    continue
                through._base_manager.filter(**{f"{many.m2m_field_name()}__in": pks}).delete()
            # Not .delete(): the app protects a chat's model calls, and a copy's go with it.
            model._base_manager.filter(pk__in=pks)._raw_delete(connection.alias)


def every_row_of(session: Session) -> dict[type[models.Model], set[Any]]:
    """Like chat.session_copy.rows_of, over every table: rows the copy doesn't carry over,
    such as a picture's progress line, link to the session's rows too."""
    tables = apps.get_models(include_auto_created=True)
    found: dict[type[models.Model], set[Any]] = defaultdict(set)
    found[Session].add(session.pk)
    grew = True
    while grew:
        grew = False
        for model in tables:
            for link in model._meta.concrete_fields:
                targets = found.get(link.related_model) if link.is_relation else None  # type: ignore[arg-type]
                if not targets:
                    continue
                more = set(
                    model._base_manager.filter(**{f"{link.attname}__in": targets})
                    .exclude(pk__in=found[model])
                    .values_list("pk", flat=True)
                )
                if more:
                    found[model] |= more
                    grew = True
    return {model: pks for model, pks in found.items() if pks}
