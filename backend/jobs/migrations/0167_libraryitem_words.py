from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0166_product_video_place")]

    operations = [
        migrations.AddField(
            model_name="libraryitem",
            name="words",
            field=models.JSONField(
                blank=True,
                null=True,
                help_text="Overlay and product evidence from the video still check.",
            ),
        ),
    ]
