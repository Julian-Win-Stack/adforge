from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("agents", "0022_page_video_watch"),
    ]

    operations = [
        migrations.AddField(
            model_name="toolcall",
            name="tip_files",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
