import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0164_scene_photo_this_way")]

    operations = [
        migrations.CreateModel(
            name="PageVideoDownloadBudget",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("page_key", models.CharField(max_length=64)),
                ("reserved_cents", models.PositiveSmallIntegerField(db_default=0, default=0)),
                (
                    "product",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="jobs.product",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("product", "page_key"), name="one_video_budget_per_page"
                    )
                ]
            },
        ),
    ]
