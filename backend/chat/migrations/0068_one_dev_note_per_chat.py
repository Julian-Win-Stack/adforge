"""Each chat's dev notes become its one note. Only reads the old ones, which stay as they are."""

from itertools import groupby
from typing import Any

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def _where(note: Any) -> str:
    parts = [f"Ad {note.job.number}"]
    if note.finished is not None:
        parts.append(f"Version {note.finished.version}")
    if note.scene is not None:
        parts.append(f"Scene {note.scene}")
    return " · ".join(parts)


def carry_over(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    old = apps.get_model("chat", "DevNote").objects
    new = apps.get_model("chat", "ChatDevNote").objects
    notes = (
        old.filter(job__session__isnull=False)
        .select_related("job", "finished")
        .order_by("job__session_id", "created_at", "pk")
    )
    for session_id, all_parts in groupby(notes, key=lambda note: note.job.session_id):
        parts = [part for part in all_parts if part.text.strip()]
        if not parts:
            continue
        if len(parts) == 1:
            text = parts[0].text
        else:
            text = "\n\n".join(f"{_where(part)}:\n{part.text}" for part in parts)
        newest = max(parts, key=lambda part: (part.updated_at, part.pk))
        made, created = new.get_or_create(
            session_id=session_id,
            defaults={
                "text": text,
                "job_id": newest.job_id,
                "finished_id": newest.finished_id,
                "updated_by_id": newest.updated_by_id,
            },
        )
        # Saving stamps both times with now, so the old ones go in after it.
        if created:
            new.filter(pk=made.pk).update(
                created_at=parts[0].created_at, updated_at=newest.updated_at
            )


class Migration(migrations.Migration):
    dependencies = [("chat", "0067_chat_dev_note")]

    operations = [migrations.RunPython(carry_over, migrations.RunPython.noop)]
