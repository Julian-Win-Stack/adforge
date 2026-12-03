from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0129_merge_20261202_0815")]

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
