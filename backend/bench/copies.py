"""The bench's copies of a saved chat: made with the app's own copy (chat/session_copy.py), so
a test never changes the saved chat, and deleted again once the run is written.

The app never deletes a chat's rows (a chat is only marked deleted, and its model calls are
protected so its cost always adds up), so the bench deletes a copy itself: every row of the
copy, found as the copy found them, in one transaction."""

from django.db import connection, models, transaction

from chat import session_copy
from chat.models import Session


def make(session: Session) -> Session:
    """A copy of `session`, idle, with every row it has. Raises session_copy.StillWorking
    while anything in it runs."""
    return session_copy.copy(session)


def delete(copy: Session) -> None:
    """Delete the copy and every row it holds, files left in the store (other copies and the
    saved chat name the same files). Its links are checked once all its rows are gone, so the
    order the rows go in doesn't matter."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")
        rows = session_copy.rows_of(copy)
        for model, pks in rows.items():
            for many in model._meta.local_many_to_many:
                through: type[models.Model] = many.remote_field.through  # type: ignore[assignment]
                if through in rows:
                    continue
                through._base_manager.filter(**{f"{many.m2m_field_name()}__in": pks}).delete()
            # Not .delete(): the app protects a chat's model calls, and a copy's go with it.
            model._base_manager.filter(pk__in=pks)._raw_delete(connection.alias)
