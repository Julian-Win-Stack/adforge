from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0135_named_cast")]

    operations = [
        migrations.AddField(
            model_name="job",
            name="look",
            field=models.TextField(
                blank=True,
                db_default="",
                default="",
                help_text="The ad's light, colour and camera feel in the Producer's own words.",
            ),
        ),
    ]
