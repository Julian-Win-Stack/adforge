from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0164_scene_photo_this_way")]

    operations = [
        migrations.AddField(
            model_name="product",
            name="video_download_reserved_cents",
            field=models.PositiveSmallIntegerField(
                default=0,
                db_default=0,
                help_text="Sum of the charge caps sent for this page's Apify video downloads, "
                "in cents.",
            ),
        ),
    ]
