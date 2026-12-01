import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0032_merge_ad_scope_and_waiting_edits"),
        ("jobs", "0122_page_video_watch"),
    ]

    operations = [
        migrations.AddField(
            model_name="stepline",
            name="page_video_watch",
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.CASCADE, to="jobs.pagevideowatch"
            ),
        ),
    ]
