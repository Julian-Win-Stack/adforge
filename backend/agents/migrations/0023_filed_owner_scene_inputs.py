import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("agents", "0022_page_video_watch"),
        ("jobs", "0133_merge_20261202_2310"),
    ]

    operations = [
        migrations.AddField(
            model_name="askedchangefiling",
            name="before_clip",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="jobs.produceditem",
            ),
        ),
        migrations.AddField(
            model_name="askedchangefiling",
            name="scene_edits",
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
    ]
