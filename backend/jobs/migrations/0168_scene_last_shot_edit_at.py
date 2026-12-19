from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0167_libraryitem_words")]

    operations = [
        migrations.AddField(
            model_name="scene",
            name="last_shot_edit_at",
            field=models.DateTimeField(
                null=True, blank=True, help_text="When edit_scene last changed this shot's plan."
            ),
        )
    ]
