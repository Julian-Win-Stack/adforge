from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("agents", "0023_hide_old_pictures"),
    ]

    operations = [
        migrations.AddField(
            model_name="toolcall",
            name="tip_files",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
