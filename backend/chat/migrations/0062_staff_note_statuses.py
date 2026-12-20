"""A chat can carry several staff statuses: each note's one status moves into the new list."""

from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.apps.registry import Apps


def copy_status(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    StaffNote = apps.get_model("chat", "StaffNote")
    Through = StaffNote.statuses.through
    Through.objects.bulk_create(
        Through(staffnote_id=note_id, staffstatus_id=status_id)
        for note_id, status_id in StaffNote.objects.filter(status__isnull=False).values_list(
            "pk", "status_id"
        )
    )


def copy_back(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Going back keeps the first status of each note, in the menu's order."""
    StaffNote = apps.get_model("chat", "StaffNote")
    for note in StaffNote.objects.all():
        first = note.statuses.order_by("position", "pk").first()
        if first is not None:
            note.status = first
            note.save(update_fields=["status"])


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0061_dev_note"),
    ]

    operations = [
        migrations.AddField(
            model_name="staffnote",
            name="statuses",
            field=models.ManyToManyField(blank=True, related_name="+", to="chat.staffstatus"),
        ),
        migrations.RunPython(copy_status, copy_back),
        migrations.RemoveField(
            model_name="staffnote",
            name="status",
        ),
    ]
