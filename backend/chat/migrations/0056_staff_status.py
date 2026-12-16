"""Staff's fix status becomes statuses staff can add, rename, recolour and remove. The app
starts with Fixing and Fixed (each chat keeps the one it had) and Ready to send and Already
sent."""

import django.db.models.deletion
from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

# The statuses the app starts with, in order: the old saved word each replaces, its name and
# its colour.
STARTING = [
    ("fixing", "Fixing", "amber"),
    ("fixed", "Fixed", "green"),
    ("", "Ready to send", "blue"),
    ("", "Already sent", "violet"),
]


def to_statuses(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    status = apps.get_model("chat", "StaffStatus")
    note = apps.get_model("chat", "StaffNote")
    for position, (word, name, tone) in enumerate(STARTING):
        made = status.objects.create(name=name, tone=tone, position=position)
        if word:
            note.objects.filter(old_status=word).update(status=made)


def to_words(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    note = apps.get_model("chat", "StaffNote")
    for word, name, _ in STARTING:
        if word:
            note.objects.filter(status__name=name).update(old_status=word)


class Migration(migrations.Migration):
    dependencies = [("chat", "0055_session_claude_on_direct")]

    operations = [
        migrations.CreateModel(
            name="StaffStatus",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=40)),
                (
                    "tone",
                    models.CharField(
                        choices=[
                            ("amber", "Amber"),
                            ("green", "Green"),
                            ("blue", "Blue"),
                            ("violet", "Violet"),
                            ("pink", "Pink"),
                            ("teal", "Teal"),
                            ("grey", "Grey"),
                        ],
                        max_length=6,
                    ),
                ),
                ("position", models.PositiveIntegerField(default=0)),
            ],
            options={"ordering": ["position", "pk"]},
        ),
        migrations.RenameField("staffnote", "status", "old_status"),
        migrations.AddField(
            model_name="staffnote",
            name="status",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="chat.staffstatus",
            ),
        ),
        migrations.RunPython(to_statuses, to_words),
        migrations.RemoveField("staffnote", "old_status"),
    ]
